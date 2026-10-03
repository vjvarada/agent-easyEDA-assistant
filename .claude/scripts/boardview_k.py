#!/usr/bin/env python3
"""boardview_k.py -- a pcbnew-canvas-style 2D raster of a `.kicad_pcb`, without pcbnew or kicad-cli.

    python boardview_k.py --board <b> [--source x.kicad_pcb] [-o .tmp/<b>-view.png] [--size 960] [--ratsnest]
    python boardview_k.py --board <b> --snapshot [boards/<b>/<b>.snapshot.json] [--geom live-geom.json] ...

KiCad's default colour theme (F.Cu red, In1 green, In2 orange, B.Cu blue, TH pads yellow, vias
grey, dark-blue background), zones as translucent fills, silk lines + designators, Edge.Cuts,
and a rat's nest (white, dimmed) for the pads still unconnected -- the same view the
GPT-6 Astra clip shows on its left, drawn from the file so it can be redrawn per frame in
milliseconds. `Connectivity` is the union-find over pads/tracks/vias/zone fills that decides
which rat's-nest lines remain; the film adds copper one item at a time and asks it.

SNAPSHOT MODE (`--snapshot`) draws the same picture from a placement SNAPSHOT instead of a
`.kicad_pcb`: the JSON `kicadsnap.snapshot()` writes for a KiCad board and `placescore.read_live()`
captures from the live EasyEDA Pro board (components: des / footprint / at_mm / rot / layer + the
pads the tool saw; outline_segments_mm; mounting_holes_mm). Pad SHAPES come from the footprint
cache (`$AGENT_CACHE_DIR/footprint-metrics.json`, the EasyEDA cache by default, `cache-kicad` for a
KiCad board) placed with `pcbmetrics.apply_transform`, and every cache-placed pad is CHECKED against
the snapshot's own absolute pad centre: a part whose cache placement lands > 0.05 mm off, or whose
footprint the cache does not know, is drawn from the snapshot's pads instead and named in the
report. An EasyEDA snapshot is Y-UP (the API frame; `placescore` records no `frame` key) and is
flipped onto this y-down canvas; a kicadsnap one says `"frame": "y-down"` and is not. No silk
exists in a snapshot, so the cache's measured package outline (`body_poly_mm`) stands in for it.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402
import kicadpcb as kp  # noqa: E402
from viaclear_k import pad_shape, pad_layers  # noqa: E402
from dsngen_k import outline_segments, chain, arc_points  # noqa: E402

from shapely import affinity  # noqa: E402
from shapely.geometry import LineString, Point, Polygon  # noqa: E402
from shapely.strtree import STRtree  # noqa: E402

# KiCad "KiCad Default" board theme
BG = (0, 16, 35)
LAYER_RGB = {"F.Cu": (200, 52, 52), "In1.Cu": (127, 200, 127), "In2.Cu": (206, 125, 44), "In3.Cu": (76, 76, 76),
             "In4.Cu": (190, 190, 190), "B.Cu": (77, 127, 196)}
PAD_TH = (194, 194, 0)
VIA = (236, 236, 236)
HOLE = (0, 16, 35)
# A HOLE IS THE COLOUR OF THE BOARD, so on its own it is only visible as the gap it
# leaves in a copper annulus -- and a NON-PLATED hole has no annulus: its pad and its
# drill are the same diameter, so the fill landed on a zero-width ring and all four M3
# mounting holes rendered as bare background (seen 2026-09-14 on stratos2-comms). Every
# hole now gets a rim, which is also how pcbnew draws one.
HOLE_RIM = (158, 162, 170)
SILK_F = (242, 237, 161)
SILK_B = (232, 178, 167)
EDGE = (208, 210, 205)
RATS = (245, 245, 245)
COPPER_ORDER = ["B.Cu", "In4.Cu", "In3.Cu", "In2.Cu", "In1.Cu", "F.Cu"]     # back to front


class View:
    def __init__(self, bbox, w: int, h: int, margin_mm: float = 3.0):
        x0, y0, x1, y1 = bbox
        x0 -= margin_mm; y0 -= margin_mm; x1 += margin_mm; y1 += margin_mm
        self.s = min(w / (x1 - x0), h / (y1 - y0))
        self.ox = (w - (x1 - x0) * self.s) / 2 - x0 * self.s
        self.oy = (h - (y1 - y0) * self.s) / 2 - y0 * self.s
        self.w, self.h = w, h

    def px(self, x: float, y: float) -> tuple[float, float]:
        return (x * self.s + self.ox, y * self.s + self.oy)

    def poly(self, pts) -> list[tuple[float, float]]:
        return [self.px(x, y) for x, y in pts]


def blend(bbox_a, bbox_b, t: float):
    return tuple(a + (b - a) * t for a, b in zip(bbox_a, bbox_b))


def _xy(n, tagname):
    a = kd.first(n, tagname)
    return (float(a[1]), float(a[2])) if a is not None else None


def _net_name(n, net_by_idx: dict) -> str:
    r = kd._net_ref(kd.first(n, "net"))
    if r is None:
        return ""
    return r[1] or net_by_idx.get(r[0] or -1, "") or ""


def net_index(pcb: kd.Pcb) -> dict[int, str]:
    out = {}
    for n in kd.all_(pcb.root, "net"):
        a = kd.atoms(n)
        if len(a) >= 2:
            out[int(a[0])] = str(a[1])
    return out


# --------------------------------------------------------------------------- geometry model

def fp_transform(fp) -> tuple[float, float, float, bool]:
    x, y, rot = kd.at(fp)
    layer = (kd.first(fp, "layer") or ["", "F.Cu"])[1]
    return x, y, rot, str(layer).startswith("B.")


def local_to_world(fp, lx: float, ly: float) -> tuple[float, float]:
    x, y, rot, _ = fp_transform(fp)
    return kp.pad_world(x, y, rot, lx, ly)


def pad_polygon(fp, q: dict) -> Polygon:
    """Pad copper in world mm; custom pads use their gr_poly primitives (J6's USB-C shield tabs)."""
    if q.get("shape") == "custom":
        prims = kd.first(q["node"], "primitives")
        polys = []
        for g in kd.all_(prims, "gr_poly") if prims is not None else []:
            pts = [tuple(float(v) for v in kd.atoms(xy)) for xy in kd.all_(kd.first(g, "pts"), "xy")]
            if len(pts) >= 3:
                polys.append(Polygon(pts))
        if polys:
            g = polys[0]
            for p in polys[1:]:
                g = g.union(p)
            # primitives are in the pad's own frame: rotate by the ABSOLUTE pad angle, then place
            rot = float(q.get("abs_rot") or 0.0)
            g = affinity.rotate(g, -rot, origin=(0, 0)) if rot % 360 else g
            return affinity.translate(g, float(q["wx"]), float(q["wy"]))
    return pad_shape(q)


def board_pads(pcb: kd.Pcb, copper: list[str]) -> list[dict]:
    """[{ref, number, net, layers, geom, x, y, th, drill}] for every pad on the board."""
    out = []
    for fp in pcb.footprints():
        ref = kd.prop(fp, "Reference") or "?"
        for q in kp.footprint_pads_world(fp):
            net = q["net"][1] if q["net"] else ""
            g = pad_polygon(fp, q)
            d = q.get("drill")
            nums = [float(v) for v in (d or []) if not hasattr(v, "startswith")] if d else []
            out.append({"ref": ref, "number": q["number"], "net": net, "layers": pad_layers(q, copper), "geom": g,
                        "x": float(q["wx"]), "y": float(q["wy"]), "th": q["kind"] != "smd", "drill": max(nums) if nums else 0.0,
                        "kind": q["kind"]})
    return out


def copper_item(n, net_by_idx: dict, copper: list[str]) -> dict | None:
    """A segment/arc/via/zone node -> {net, layers, geoms}; zones carry one geom per filled layer."""
    t = kd.tag(n)
    net = _net_name(n, net_by_idx)
    if t == "segment":
        a, b = _xy(n, "start"), _xy(n, "end")
        w = float(kd.first(n, "width")[1]); lay = str(kd.first(n, "layer")[1])
        return {"tag": t, "net": net, "layers": [lay], "geoms": [LineString([a, b]).buffer(w / 2, 6)], "w": w, "pts": [a, b]}
    if t == "arc":
        a, m, b = _xy(n, "start"), _xy(n, "mid"), _xy(n, "end")
        w = float(kd.first(n, "width")[1]); lay = str(kd.first(n, "layer")[1])
        pts = arc_points(a, m, b, 12)
        return {"tag": t, "net": net, "layers": [lay], "geoms": [LineString(pts).buffer(w / 2, 6)], "w": w, "pts": pts}
    if t == "via":
        a = _xy(n, "at"); sz = float(kd.first(n, "size")[1]); dr = kd.first(n, "drill")
        ls = kd.first(n, "layers")
        lays = [str(v) for v in kd.atoms(ls)] if ls else ["F.Cu", "B.Cu"]
        if set(lays) >= {"F.Cu", "B.Cu"} or not lays:
            lays = list(copper)
        return {"tag": t, "net": net, "layers": lays, "geoms": [Point(a).buffer(sz / 2, 8)] * len(lays), "size": sz,
                "drill": float(dr[1]) if dr is not None else sz / 2, "at": a}
    if t == "zone":
        geoms, lays = [], []
        for fpg in kd.all_(n, "filled_polygon"):
            fl = kd.first(fpg, "layer")
            pts = [tuple(float(v) for v in kd.atoms(q)) for q in kd.all_(kd.first(fpg, "pts"), "xy")]
            if fl is not None and len(pts) >= 3:
                g = Polygon(pts).buffer(0)
                if not g.is_empty:
                    geoms.append(g); lays.append(str(kd.atoms(fl)[0]))
        return {"tag": t, "net": net, "layers": lays, "geoms": geoms, "node": n}
    return None


def board_items(pcb: kd.Pcb, copper: list[str] | None = None) -> list[dict]:
    copper = copper or kb.copper_layers(pcb)
    nbi = net_index(pcb)
    return [it for it in (copper_item(n, nbi, copper) for n in pcb.root if isinstance(n, list)
                          and kd.tag(n) in ("segment", "arc", "via", "zone")) if it]


def part_points(pcb) -> list[tuple[str, float, float]]:
    """(ref, x, y) of every part, from a `.kicad_pcb` or a SnapBoard -- the one place the
    framing/report code asks where the parts are."""
    if isinstance(pcb, SnapBoard):
        return [(p["ref"], p["x"], p["y"]) for p in pcb.parts]
    return [(kd.prop(fp, "Reference") or "?", kd.at(fp)[0], kd.at(fp)[1]) for fp in pcb.footprints()]


# --------------------------------------------------------------------------- snapshot mode

SNAP_LAYER = {1: "F.Cu", 2: "B.Cu", 15: "In1.Cu", 16: "In2.Cu", 17: "In3.Cu", 18: "In4.Cu"}   # kicadsnap.LAYER_ID
SNAP_BOTTOM = 2
SNAP_TOL_MM = 0.05      # a cache-placed pad must land this close to the snapshot's own centre


def _snap_shape(token: str, w: float, h: float) -> str:
    """EasyEDA/kicadsnap pad token -> the KiCad shape `viaclear_k.pad_shape` draws."""
    t = (token or "RECT").upper()
    if t == "ELLIPSE":
        return "circle" if abs(w - h) < 1e-6 else "oval"
    if t == "OVAL":
        return "oval"
    return "rect"          # RECT, POLYGON (the cache carries no polygon points), anything else


class SnapBoard:
    """A board read from a SNAPSHOT instead of a `.kicad_pcb`.

    Quacks like the parts of `kicaddoc.Pcb` the renderer touches (`root`, `footprints()`,
    `graphics()` -- all empty, a snapshot has no s-expression nodes) and carries what the
    snapshot DOES have: `parts`, `edges` (outline segments), `holes` (standalone mounting
    holes), `bodies` (measured package outlines from the cache), `copper`. `pads()` and
    `items()` return exactly what `board_pads`/`board_items` return for a file, so
    `draw`, `Connectivity`, `full_ratsnest` and `block_frames` run unchanged.

    FRAME. Everything is converted to this renderer's y-DOWN board mm on the way in: a
    kicadsnap snapshot (`frame: "y-down"`, or `doc.type == "kicad_pcb"`) is taken as is; an
    EasyEDA one (`placescore.read_live()`, y-UP -- the BOARD record measures its rectangle
    DOWNWARD from a corner at +y, so +y is the top) has every y negated. The footprint transform
    (`pcbmetrics.apply_transform`, the PROBED one for whichever cache is selected) is applied in
    the snapshot's native frame FIRST, then the flip; a pad angle is visual-CCW in both tools,
    which the flip preserves, so `pad_shape` gets the same angle either way.

    PAD SIZES differ between the two caches and the code says so rather than guessing: a
    kicadsnap cache pad (`kind` present) carries w/h in the PAD's own frame plus its library
    angle, so the drawn angle is that plus the part's; an EasyEDA cache pad has w/h ALREADY
    SWAPPED into the footprint frame for a 90-degree pad (pcbmetrics.cmd_measure), so only the
    part's rotation applies. Its `hole_mm_unverified` is the 10x-too-small API number, so a
    through-hole pad is coloured as one but no drill is drawn from it.
    """

    def __init__(self, path, geom=None):
        import json as _json
        p = Path(path)
        snap = _json.loads(p.read_text(encoding="utf-8"))
        self.path = p
        self.snap = snap
        self.root: list = []
        doc = snap.get("doc") or {}
        self.ydown = snap.get("frame") == "y-down" or doc.get("type") == "kicad_pcb"
        Y = (lambda y: float(y)) if self.ydown else (lambda y: -float(y))
        self._Y = Y
        self.edges = [(float(s[0]), Y(s[1]), float(s[2]), Y(s[3])) for s in (snap.get("outline_segments_mm") or [])
                      if len(s) >= 4]
        self.holes = [(float(h[0]), Y(h[1]), float(h[2])) for h in (snap.get("mounting_holes_mm") or []) if len(h) >= 3]
        self.parts = [{"ref": c["des"], "x": float(c["at_mm"][0]), "y": Y(c["at_mm"][1]),
                       "rot": float(c.get("rot") or 0.0), "bottom": c.get("layer") == SNAP_BOTTOM}
                      for c in (snap.get("components") or [])]
        # tracks / vias, in the `.tmp/live-geom.json` shape (kicadsnap.live_geom / routecheck):
        # inside the snapshot as `segs` / `vias`, or from a separate --geom file
        g = snap
        if geom:
            g = _json.loads(Path(geom).read_text(encoding="utf-8"))
        self.segs = list(g.get("segs") or [])
        self.vias = list(g.get("vias") or [])
        # poured/filled copper (coppersnap.py). A snapshot alone has none, which
        # is why a board's power PLANES were invisible in the hub even after the
        # tracks arrived (user, 2026-09-20: "I don't see the polygons").
        self.pours = list(g.get("pours") or [])
        # copper layers: a snapshot does not say; take `copper_layers` (an int) when it carries
        # one, else whatever the tracks use, else two
        ids = {int(s.get("layer") or 1) for s in self.segs}
        n = snap.get("copper_layers")
        want = max(0, int(n) - 2) if isinstance(n, int) else 0
        inner = [SNAP_LAYER[i] for k, i in enumerate((15, 16, 17, 18)) if i in ids or k < want]
        self.copper = ["F.Cu"] + inner + ["B.Cu"]
        self.fallback: list[tuple[str, str]] = []     # (ref, why) drawn from the snapshot's own pads
        self.unknown: list[str] = []                  # footprints the cache does not know
        self.bodies: list[tuple[str, list[list[tuple[float, float]]], bool]] = []
        self._pads: list[dict] | None = None

    # ---- the Pcb surface the renderer reads
    def footprints(self) -> list:
        return []

    def graphics(self, layer: str) -> list:
        return []

    def layers(self) -> list:
        return []

    # ---- geometry
    def pads(self) -> list[dict]:
        if self._pads is not None:
            return self._pads
        import json as _json
        import pcbmetrics as pm
        cache, by_name = {}, {}
        if pm.CACHE.exists():
            cache = _json.loads(pm.CACHE.read_text(encoding="utf-8")).get("footprints") or {}
            for k, e in cache.items():
                by_name.setdefault(e.get("name") or k.split(":")[-1], e)
        try:
            cand = pm.fitted_transform()
        except SystemExit:
            cand = None
        Y = self._Y
        out: list[dict] = []
        for c in self.snap.get("components") or []:
            ref = c["des"]
            at = (float(c["at_mm"][0]), float(c["at_mm"][1]))
            rot = float(c.get("rot") or 0.0)
            bottom = c.get("layer") == SNAP_BOTTOM
            spads = c.get("pads") or []
            nets = {str(q["n"]): q.get("net") or "" for q in spads}
            entry = cache.get(c.get("footprint") or "") or by_name.get(c.get("footprint_name") or "")
            built = None
            if entry and cand and entry.get("pads"):
                cand_pads = []
                for q in entry["pads"]:
                    rx, ry = pm.apply_transform((float(q["at_mm"][0]), float(q["at_mm"][1])), rot, bottom, cand)
                    w, h = float(q.get("w_mm") or 0.0), float(q.get("h_mm") or 0.0)
                    if "kind" in q:                                   # kicadsnap cache: pad-frame w/h + library angle
                        ang = float(q.get("rot_deg") or 0.0) + (-rot if bottom else rot)
                        kind = q["kind"]
                        drill = float(q.get("hole_mm") or 0.0)
                    else:                                             # EasyEDA cache: footprint-frame w/h already
                        ang = -rot if bottom else rot
                        kind = "thru_hole" if q.get("hole_mm_unverified") else "smd"
                        drill = 0.0
                    cand_pads.append({"n": str(q["n"]), "x": at[0] + rx, "y": at[1] + ry, "w": w, "h": h,
                                      "rot": ang, "shape": _snap_shape(q.get("shape"), w, h), "kind": kind, "drill": drill})
                # CHECK the placement against the snapshot's own absolute centres: same numbers, same
                # count, every one within SNAP_TOL_MM -- or the cache entry is not this part.
                sp = {str(q["n"]): (float(q["at_mm"][0]), float(q["at_mm"][1])) for q in spads}
                if spads:
                    cp = {q["n"]: (q["x"], q["y"]) for q in cand_pads}
                    if set(cp) != set(sp):
                        self.fallback.append((ref, f"cache has pads {sorted(cp)[:4]}.. vs snapshot {sorted(sp)[:4]}.."))
                    else:
                        dev = max(math.dist(cp[k], sp[k]) for k in sp)
                        if dev > SNAP_TOL_MM:
                            self.fallback.append((ref, f"cache placement {dev:.3f} mm off the snapshot pads"))
                        else:
                            built = cand_pads
                else:
                    built = cand_pads
            elif not entry:
                self.unknown.append(ref)
            if built is None:
                built = []
                for q in spads:
                    w, h = float(q.get("w_mm") or 0.0), float(q.get("h_mm") or 0.0)
                    # kicadsnap: absolute angle. EasyEDA (placescore._pad_mm): w/h are ALREADY the axis-aligned box,
                    # so the angle is 0 -- turning them by the part's rotation again drew a 90-degree SOT-583's
                    # eight pins as two solid bars in the hub (U14, stratos2-comms-v2, 2026-10-03)
                    ang = float(q["rot_deg"]) if q.get("rot_deg") is not None else 0.0
                    hole = bool(q.get("hole"))
                    built.append({"n": str(q["n"]), "x": float(q["at_mm"][0]), "y": float(q["at_mm"][1]), "w": w, "h": h,
                                  "rot": ang, "shape": _snap_shape(q.get("shape"), w, h),
                                  "kind": "thru_hole" if hole else "smd", "drill": 0.0})
            for q in built:
                th = q["kind"] != "smd"
                wq = {"w": q["w"], "h": q["h"], "wx": q["x"], "wy": Y(q["y"]), "rot": q["rot"], "shape": q["shape"],
                      "kind": q["kind"]}
                geom = pad_shape(wq) if q["w"] > 0 and q["h"] > 0 else Point(wq["wx"], wq["wy"]).buffer(0.25, 8)
                out.append({"ref": ref, "number": q["n"], "net": nets.get(q["n"], ""),
                            "layers": list(self.copper) if th else (["B.Cu"] if bottom else ["F.Cu"]),
                            "geom": geom, "x": wq["wx"], "y": wq["wy"], "th": th, "drill": q["drill"], "kind": q["kind"]})
            # the measured package outline stands in for the silk the snapshot never had
            if entry and cand and entry.get("body_poly_mm") and entry.get("body_source") == "shape":
                rings = []
                poly = entry["body_poly_mm"]
                # EasyEDA cache: a LIST of rings; kicadsnap cache: ONE ring of [x, y] pairs
                if poly and len(poly[0]) == 2 and not isinstance(poly[0][0], (list, tuple)):
                    poly = [poly]
                for ring in poly:
                    pts = []
                    for lx, ly in ring:
                        rx, ry = pm.apply_transform((float(lx), float(ly)), rot, bottom, cand)
                        pts.append((at[0] + rx, Y(at[1] + ry)))
                    if len(pts) >= 3:
                        rings.append(pts)
                if rings:
                    self.bodies.append((ref, rings, bottom))
        self._pads = out
        return out

    def items(self) -> list[dict]:
        """Tracks, vias and poured copper in `board_items` shape. A bare placement
        snapshot carries no fills; a copper file from `coppersnap.py` does, and
        they arrive here as `zone` items so the renderer's existing translucent
        per-layer zone pass draws them."""
        Y = self._Y
        out = []
        for s in self.segs:
            a = (float(s["a"][0]), Y(s["a"][1])); b = (float(s["b"][0]), Y(s["b"][1]))
            w = 2.0 * float(s.get("hw") or 0.1)
            lay = SNAP_LAYER.get(int(s.get("layer") or 1), "F.Cu")
            out.append({"tag": "segment", "net": s.get("net") or "", "layers": [lay],
                        "geoms": [LineString([a, b]).buffer(w / 2, 6)], "w": w, "pts": [a, b]})
        for v in self.vias:
            at = (float(v["x"]), Y(v["y"]))
            sz = 2.0 * float(v.get("r") or 0.3)
            out.append({"tag": "via", "net": v.get("net") or "", "layers": list(self.copper),
                        "geoms": [Point(at).buffer(sz / 2, 8)] * len(self.copper), "size": sz,
                        "drill": float(v.get("drill") or sz / 2), "at": at})
        for z in self.pours:
            rings = z.get("rings") or []
            if not rings or len(rings[0]) < 3:
                continue
            shell = [(float(x), Y(y)) for x, y in rings[0]]
            holes = [[(float(x), Y(y)) for x, y in r] for r in rings[1:] if len(r) >= 3]
            pg = Polygon(shell, holes or None)
            if not pg.is_valid:
                pg = pg.buffer(0)
            if pg.is_empty:
                continue
            lay = SNAP_LAYER.get(int(z.get("layer") or 1), "F.Cu")
            out.append({"tag": "zone", "net": z.get("net") or "", "layers": [lay],
                        "geoms": [pg]})
        return out

    def report(self) -> str:
        lines = []
        if self.fallback:
            lines.append(f"{len(self.fallback)} part(s) drawn from the snapshot's own pads, not the cache: "
                         + "; ".join(f"{r} ({why})" for r, why in self.fallback[:6]) + (" ..." if len(self.fallback) > 6 else ""))
        if self.unknown:
            lines.append(f"{len(self.unknown)} footprint(s) not in the cache (pads as the snapshot reports them): "
                         + ", ".join(sorted(self.unknown)[:10]) + (" ..." if len(self.unknown) > 10 else ""))
        return "\n".join(lines)


# --------------------------------------------------------------------------- connectivity

class Connectivity:
    """Union-find over pads and copper items of one board; items join in the order the film reveals them."""

    def __init__(self, pads: list[dict], items: list[dict]):
        self.pads, self.items = pads, items
        self.parent = list(range(len(pads) + len(items)))
        self.added = [True] * len(pads) + [False] * len(items)
        self._nodes: dict[tuple[str, str], list[tuple[int, object]]] = {}
        for i, p in enumerate(pads):
            for l in p["layers"]:
                self._nodes.setdefault((p["net"], l), []).append((i, p["geom"]))
        for j, it in enumerate(items):
            for l, g in zip(it["layers"], it["geoms"]):
                self._nodes.setdefault((it["net"], l), []).append((len(pads) + j, g))
        self._tree: dict[tuple[str, str], tuple[STRtree, list]] = {}
        for k, lst in self._nodes.items():
            self._tree[k] = (STRtree([g for _, g in lst]), lst)
        self.version: dict[str, int] = {}

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra

    def add(self, j: int) -> None:
        it = self.items[j]
        node = len(self.pads) + j
        self.added[node] = True
        for l, g in zip(it["layers"], it["geoms"]):
            tree, lst = self._tree[(it["net"], l)]
            for k in tree.query(g):
                other, og = lst[int(k)]
                if other == node or not self.added[other]:
                    continue
                if g.intersects(og):
                    self.union(node, other)
        self.version[it["net"]] = self.version.get(it["net"], 0) + 1

    def ratsnest(self, net: str, pad_ids: list[int], pos: dict[int, tuple[float, float]] | None = None) -> list[tuple[tuple, tuple]]:
        """MST between the connected components of a net's pads: [(xy, xy)]."""
        comps: dict[int, list[int]] = {}
        for i in pad_ids:
            comps.setdefault(self.find(i), []).append(i)
        if len(comps) < 2:
            return []
        P = (lambda i: pos[i]) if pos else (lambda i: (self.pads[i]["x"], self.pads[i]["y"]))
        groups = list(comps.values())

        def link(gi, gj):
            b = (1e18, None, None)
            for i in groups[gi]:
                pi = P(i)
                for j in groups[gj]:
                    pj = P(j)
                    d = (pi[0] - pj[0]) ** 2 + (pi[1] - pj[1]) ** 2
                    if d < b[0]:
                        b = (d, pi, pj)
            return b
        best = {g: link(0, g) for g in range(1, len(groups))}
        out = []
        while best:
            g = min(best, key=lambda k: best[k][0])
            d, a, b = best.pop(g)
            out.append((a, b))
            for k in list(best):
                cand = link(g, k)
                if cand[0] < best[k][0]:
                    best[k] = cand
        return out


def full_ratsnest(pads: list[dict], conn: Connectivity | None = None, pos=None) -> list:
    by_net: dict[str, list[int]] = {}
    for i, p in enumerate(pads):
        if p["net"] and not p["net"].startswith("unconnected-"):
            by_net.setdefault(p["net"], []).append(i)
    out = []
    conn = conn or Connectivity(pads, [])
    for net, ids in by_net.items():
        if len(ids) >= 2:
            out += conn.ratsnest(net, ids, pos)
    return out


# --------------------------------------------------------------------------- drawing

def _polys(g):
    return list(g.geoms) if g.geom_type == "MultiPolygon" else [g]


def _text_at(img, view, xy, txt, col, font, rot: float = 0.0):
    """Stamp `txt` centred on a world point, rotated like the board rotates it.

    PIL cannot draw rotated text directly, so it is rendered flat and rotated as an image.
    Silk text that reads sideways on the board must read sideways here, or a legend that
    collides with a part looks fine in the picture and wrong on the fabricated board.
    """
    from PIL import Image, ImageDraw
    if not txt:
        return
    d0 = ImageDraw.Draw(img)
    # Silk text may be MULTILINE, and textlength() refuses a string with a newline in it -- which
    # took the whole board render down with a ValueError. Measure the widest line and stack them.
    lines = str(txt).splitlines() or [""]
    w = int(max(d0.textlength(l, font=font) for l in lines)) + 4
    h = int(font.size * 1.35 * len(lines)) + 4
    tile = Image.new("RGBA", (max(w, 1), max(h, 1)), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    for i, l in enumerate(lines):
        td.text((2, 2 + i * font.size * 1.35), l, fill=col, font=font)
    rot = rot % 360
    if rot:
        tile = tile.rotate(rot, expand=True, resample=Image.BICUBIC)
    x, y = view.px(*xy)
    img.alpha_composite(tile, (int(x - tile.width / 2), int(y - tile.height / 2)))


def silk_texts(pcb: kd.Pcb):
    """Every piece of text that is actually printed on a silk layer, in world coordinates."""
    out = []
    for n in pcb.root:
        if not (isinstance(n, list) and kd.tag(n) == "gr_text"):
            continue
        ln = kd.first(n, "layer")
        lname = str(kd.atoms(ln)[0]) if ln is not None else ""
        if lname not in ("F.SilkS", "B.SilkS") or kd.first(n, "hide") is not None:
            continue
        at = kd.first(n, "at")
        out.append((str(n[1]), (float(at[1]), float(at[2])),
                    float(at[3]) if len(at) > 3 else 0.0, lname == "B.SilkS"))
    for fp in pcb.footprints():
        _, _, frot, bottom = fp_transform(fp)
        for t in kd.all_(fp, "fp_text"):
            ln = kd.first(t, "layer")
            lname = str(kd.atoms(ln)[0]) if ln is not None else ""
            if lname not in ("F.SilkS", "B.SilkS") or kd.first(t, "hide") is not None:
                continue
            if str(t[1]) == "reference":       # already drawn as the designator
                continue
            at = kd.first(t, "at")
            txt = str(t[2])
            if "${REFERENCE}" in txt:
                txt = txt.replace("${REFERENCE}", kd.prop(fp, "Reference") or "")
            out.append((txt, local_to_world(fp, float(at[1]), float(at[2])),
                        (float(at[3]) if len(at) > 3 else 0.0) + frot, bottom))
    return out


def draw(pcb: kd.Pcb, view: View, *, pads=None, items=None, rats=None, dim_layers=(), show_ref=True,
         free_gfx=None):
    from PIL import Image, ImageDraw, ImageFont
    snap = isinstance(pcb, SnapBoard)
    copper = pcb.copper if snap else kb.copper_layers(pcb)
    if pads is None:
        pads = pcb.pads() if snap else board_pads(pcb, copper)
    if items is None:
        items = pcb.items() if snap else board_items(pcb, copper)
    img = Image.new("RGBA", (view.w, view.h), BG + (255,))
    layers_present = [l for l in COPPER_ORDER if l in copper]
    s = view.s
    try:
        font = ImageFont.truetype("arial.ttf", max(9, int(1.0 * s)))
    except OSError:
        font = ImageFont.load_default()

    def layer_img():
        return Image.new("RGBA", (view.w, view.h), (0, 0, 0, 0))

    # zones: translucent fill per layer, back to front
    for l in layers_present:
        zs = [(ll, g) for it in items if it["tag"] == "zone" for ll, g in zip(it["layers"], it["geoms"]) if ll == l]
        if not zs:
            continue
        ov = layer_img(); d = ImageDraw.Draw(ov)
        rgb = LAYER_RGB.get(l, (150, 150, 150))
        a = 80 if l in dim_layers else 105
        for _, g in zs:
            for p in _polys(g):
                d.polygon(view.poly(p.exterior.coords), fill=rgb + (a,))
                for hole in p.interiors:
                    d.polygon(view.poly(hole.coords), fill=(0, 0, 0, 0))
        img.alpha_composite(ov)
    # tracks + smd pads per layer, back to front
    for l in layers_present:
        ov = layer_img(); d = ImageDraw.Draw(ov)
        rgb = LAYER_RGB.get(l, (150, 150, 150))
        a = 150 if l in dim_layers else 235
        for it in items:
            if it["tag"] in ("segment", "arc") and it["layers"][0] == l:
                w = max(1, int(round(it["w"] * s)))
                pts = view.poly(it["pts"])
                d.line(pts, fill=rgb + (a,), width=w, joint="curve")
                r = w / 2
                for x, y in (pts[0], pts[-1]):
                    d.ellipse([x - r, y - r, x + r, y + r], fill=rgb + (a,))
        for p in pads:
            if p["th"] or l not in p["layers"]:
                continue
            for pg in _polys(p["geom"]):
                d.polygon(view.poly(pg.exterior.coords), fill=rgb + (a,))
        img.alpha_composite(ov)
    # through-hole pads + vias
    ov = layer_img(); d = ImageDraw.Draw(ov)
    for p in pads:
        if not p["th"]:
            continue
        col = PAD_TH if p["kind"] == "thru_hole" else (120, 120, 120)
        for pg in _polys(p["geom"]):
            d.polygon(view.poly(pg.exterior.coords), fill=col + (235,))
        if p["drill"] > 0:
            r = p["drill"] / 2 * s
            x, y = view.px(p["x"], p["y"])
            d.ellipse([x - r, y - r, x + r, y + r], fill=HOLE + (255,),
                      outline=HOLE_RIM + (255,), width=max(1, int(round(0.12 * s))))
    for it in items:
        if it["tag"] != "via":
            continue
        x, y = view.px(*it["at"])
        r = it["size"] / 2 * s
        d.ellipse([x - r, y - r, x + r, y + r], fill=VIA + (235,))
        r2 = it["drill"] / 2 * s
        d.ellipse([x - r2, y - r2, x + r2, y + r2], fill=HOLE + (255,),
                  outline=HOLE_RIM + (200,), width=1)
    # standalone mounting holes (a snapshot lists them apart from the parts; in a file they are
    # MountingHole footprints and were drawn as NPTH pads above)
    for hx, hy, hd in (pcb.holes if snap else []):
        r = hd / 2 * s
        x, y = view.px(hx, hy)
        d.ellipse([x - r, y - r, x + r, y + r], fill=HOLE + (255,),
                  outline=HOLE_RIM + (255,), width=max(1, int(round(0.12 * s))))
    img.alpha_composite(ov)
    # silk: the board's OWN graphics first (logos as filled polygons, hand-placed text), then the
    # footprints'. A logo is a group of gr_poly FILLS, not an outline -- stroking it draws a wireframe
    # of the letters instead of the letters.
    ov = layer_img(); d = ImageDraw.Draw(ov)
    for n in pcb.root:
        if not (isinstance(n, list) and kd.tag(n) in ("gr_poly", "gr_line", "gr_rect", "gr_circle", "gr_arc")):
            continue
        ln = kd.first(n, "layer")
        lname = str(kd.atoms(ln)[0]) if ln is not None else ""
        if lname not in ("F.SilkS", "B.SilkS"):
            continue
        if free_gfx is not None:                       # the film reveals the artwork at the end
            u = kd.first(n, "uuid")
            if u is None or str(kd.atoms(u)[0]) not in free_gfx:
                continue
        col = (SILK_B if lname == "B.SilkS" else SILK_F) + (220,)
        stroke = kd.first(n, "stroke")
        wmm = float(kd.first(stroke, "width")[1]) if stroke is not None and kd.first(stroke, "width") else 0.12
        w = max(1, int(round(wmm * s)))
        t = kd.tag(n)
        if t == "gr_poly":
            pts = [view.px(*[float(v) for v in kd.atoms(xy)]) for xy in kd.all_(kd.first(n, "pts"), "xy")]
            if len(pts) >= 3:
                d.polygon(pts, fill=col)
        elif t == "gr_line":
            d.line([view.px(*_xy(n, "start")), view.px(*_xy(n, "end"))], fill=col, width=w)
        elif t == "gr_rect":
            (x0, y0), (x1, y1) = _xy(n, "start"), _xy(n, "end")
            d.line([view.px(*q) for q in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))], fill=col, width=w)
        elif t == "gr_circle":
            c, e = _xy(n, "center"), _xy(n, "end")
            r = math.dist(c, e) * s
            x, y = view.px(*c)
            d.ellipse([x - r, y - r, x + r, y + r], outline=col, width=w)
        elif t == "gr_arc":
            pts = arc_points(_xy(n, "start"), _xy(n, "mid"), _xy(n, "end"), 12)
            d.line([view.px(*q) for q in pts], fill=col, width=w)
    for fp in pcb.footprints():
        fx, fy, frot, bottom = fp_transform(fp)
        col = (SILK_B if bottom else SILK_F) + (220,)
        for lname in ("F.SilkS", "B.SilkS"):
            for sh in kd.Footprint(root=fp).layer_shapes(lname):
                t = kd.tag(sh)
                stroke = kd.first(sh, "stroke")
                wmm = float(kd.first(stroke, "width")[1]) if stroke is not None and kd.first(stroke, "width") else 0.12
                w = max(1, int(round(wmm * s)))
                if t == "fp_line":
                    a, b = _xy(sh, "start"), _xy(sh, "end")
                    d.line([view.px(*local_to_world(fp, *a)), view.px(*local_to_world(fp, *b))], fill=col, width=w)
                elif t == "fp_rect":
                    (x0, y0), (x1, y1) = _xy(sh, "start"), _xy(sh, "end")
                    ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
                    d.line([view.px(*local_to_world(fp, *q)) for q in ring], fill=col, width=w)
                elif t == "fp_circle":
                    c, e = _xy(sh, "center"), _xy(sh, "end")
                    r = math.dist(c, e) * s
                    x, y = view.px(*local_to_world(fp, *c))
                    d.ellipse([x - r, y - r, x + r, y + r], outline=col, width=w)
                elif t == "fp_arc":
                    pts = arc_points(_xy(sh, "start"), _xy(sh, "mid"), _xy(sh, "end"), 12)
                    d.line([view.px(*local_to_world(fp, *q)) for q in pts], fill=col, width=w)
                elif t == "fp_poly":
                    pts = [tuple(float(v) for v in kd.atoms(xy)) for xy in kd.all_(kd.first(sh, "pts"), "xy")]
                    if len(pts) >= 2:
                        d.line([view.px(*local_to_world(fp, *q)) for q in pts + pts[:1]], fill=col, width=w)
        if show_ref and s >= 6:
            ref = kd.prop(fp, "Reference") or ""
            rp = None
            for pr in kd.all_(fp, "property"):
                if kd.atoms(pr)[:1] == ["Reference"] and kd.first(pr, "hide") is None:
                    rp = kd.first(pr, "at")
            if rp is not None:
                x, y = view.px(*local_to_world(fp, float(rp[1]), float(rp[2])))
            else:
                x, y = view.px(fx, fy)
            tw = d.textlength(ref, font=font)
            d.text((x - tw / 2, y - font.size / 2), ref, fill=col, font=font)
    if snap:
        # no silk in a snapshot: the cache's measured package outline, then the designator at
        # the part's origin (a snapshot records no reference-text position)
        w = max(1, int(round(0.12 * s)))
        for ref, rings, bottom in pcb.bodies:
            col = (SILK_B if bottom else SILK_F) + (220,)
            for ring in rings:
                d.line(view.poly(ring + ring[:1]), fill=col, width=w)
        if show_ref and s >= 6:
            for part in pcb.parts:
                col = (SILK_B if part["bottom"] else SILK_F) + (220,)
                x, y = view.px(part["x"], part["y"])
                tw = d.textlength(part["ref"], font=font)
                d.text((x - tw / 2, y - font.size / 2), part["ref"], fill=col, font=font)
    img.alpha_composite(ov)
    # Silk TEXT -- legends, polarity marks, pin-1 marks. Composited after the silk graphics so a
    # legend sits on top of the outline it labels, and stamped rotated: `BRIDGE=BUS END` beside a
    # solder jumper is an assembly instruction, and one printed the wrong way round is as good as
    # missing.
    if s >= 4:
        try:
            tfont = ImageFont.truetype("arial.ttf", max(7, int(0.8 * s)))
        except OSError:
            tfont = font
        for txt, xy, rot, bottom in silk_texts(pcb):
            _text_at(img, view, xy, txt, (SILK_B if bottom else SILK_F) + (235,), tfont, -rot)
    # edge cuts
    ov = layer_img(); d = ImageDraw.Draw(ov)
    w = max(1, int(round(0.1 * s)))
    for g in pcb.graphics("Edge.Cuts"):
        t = kd.tag(g)
        if t == "gr_line":
            d.line([view.px(*_xy(g, "start")), view.px(*_xy(g, "end"))], fill=EDGE + (255,), width=w)
        elif t == "gr_arc":
            d.line(view.poly(arc_points(_xy(g, "start"), _xy(g, "mid"), _xy(g, "end"), 16)), fill=EDGE + (255,), width=w)
        elif t == "gr_rect":
            (x0, y0), (x1, y1) = _xy(g, "start"), _xy(g, "end")
            d.rectangle([view.px(x0, y0), view.px(x1, y1)], outline=EDGE + (255,), width=w)
        elif t == "gr_circle":
            c, e = _xy(g, "center"), _xy(g, "end")
            r = math.dist(c, e) * s; x, y = view.px(*c)
            d.ellipse([x - r, y - r, x + r, y + r], outline=EDGE + (255,), width=w)
    for x0, y0, x1, y1 in (pcb.edges if snap else []):
        d.line([view.px(x0, y0), view.px(x1, y1)], fill=EDGE + (255,), width=w)
    img.alpha_composite(ov)
    # rat's nest
    if rats:
        ov = layer_img(); d = ImageDraw.Draw(ov)
        for a, b in rats:
            d.line([view.px(*a), view.px(*b)], fill=RATS + (150,), width=1)
        img.alpha_composite(ov)
    return img.convert("RGB")


def outline_bbox(pcb: kd.Pcb):
    """The Edge.Cuts extent, or None when the board has no closed outline yet."""
    if isinstance(pcb, SnapBoard):
        if not pcb.edges:
            return None
        xs = [v for e in pcb.edges for v in (e[0], e[2])]
        ys = [v for e in pcb.edges for v in (e[1], e[3])]
        return (min(xs), min(ys), max(xs), max(ys))
    try:
        ring = chain(outline_segments(pcb))
    except SystemExit:
        return None
    return (min(q[0] for q in ring), min(q[1] for q in ring),
            max(q[0] for q in ring), max(q[1] for q in ring))


def content_bbox(pcb: kd.Pcb, pads=None, items=None):
    """Everything the renderer will actually DRAW."""
    snap = isinstance(pcb, SnapBoard)
    copper = pcb.copper if snap else kb.copper_layers(pcb)
    if pads is None:
        pads = pcb.pads() if snap else board_pads(pcb, copper)
    if items is None:
        items = pcb.items() if snap else board_items(pcb, copper)
    xs, ys = [], []

    def take(x0, y0, x1, y1):
        xs.extend((x0, x1)); ys.extend((y0, y1))

    for p in pads:
        if not p["geom"].is_empty:
            take(*p["geom"].bounds)
    for it in items:
        if it["tag"] in ("segment", "arc"):
            for x, y in it["pts"]:
                take(x, y, x, y)
        elif it["tag"] == "via":
            x, y = it["at"]; r = it["size"] / 2
            take(x - r, y - r, x + r, y + r)
        elif it["tag"] == "zone":
            for g in it["geoms"]:
                if not g.is_empty:
                    take(*g.bounds)
    for layer in ("Edge.Cuts", "F.SilkS", "B.SilkS"):
        for g in pcb.graphics(layer):
            for tag in ("start", "end", "mid", "center", "at"):
                q = _xy(g, tag)
                if q:
                    take(q[0], q[1], q[0], q[1])
    if snap:
        for x0, y0, x1, y1 in pcb.edges:
            take(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        for hx, hy, hd in pcb.holes:
            take(hx - hd / 2, hy - hd / 2, hx + hd / 2, hy + hd / 2)
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


NEAR_MM = 120.0   # --fit near: how far beside the outline the staging area reaches


def board_bbox(pcb: kd.Pcb, fit: str = "all", pads=None, items=None):
    """What the picture should FRAME.

    Framing the Edge.Cuts ring is right for a finished board and actively misleading for one
    mid-placement: `pcbgen_k` seeds every part outside the outline, so 129 of the 135 footprints
    on stratos2-comms were simply cropped away and the render read as an empty board (reported
    2026-09-14). `all` is the union of the outline and everything drawn, which EQUALS the outline
    once nothing is left outside -- so a finished board looks exactly as it did, and a stray part
    can no longer hide off-canvas. `outline` forces the product framing.
    """
    ob = outline_bbox(pcb)
    if fit == "outline":
        if ob:
            return ob
        fit = "all"
    if fit == "near" and ob:
        # the outline plus the CLUSTER of parts staged beside it. Not a fixed radius round the
        # outline: the gallery is laid in rows that walk east, and a master block composed past
        # the last row (the MCU at 131 mm) fell outside a 120 mm window and vanished from the hub
        # -- the user could see the flash block clipped at the canvas edge and nothing beyond it.
        # So the window GROWS while any footprint sits within NEAR_MM of what it already holds:
        # a chain of staged blocks comes in whole, and one part left a metre away on its own
        # still cannot turn the board into a dot.
        pts = [(x, y) for _r, x, y in part_points(pcb)]
        win = [ob[0], ob[1], ob[2], ob[3]]
        left = list(pts)
        grew = True
        while grew and left:
            grew = False
            keep = []
            for x, y in left:
                if win[0] - NEAR_MM <= x <= win[2] + NEAR_MM and win[1] - NEAR_MM <= y <= win[3] + NEAR_MM:
                    win = [min(win[0], x), min(win[1], y), max(win[2], x), max(win[3], y)]
                    grew = True
                else:
                    keep.append((x, y))
            left = keep
        m = 4.0
        return (win[0] - m, win[1] - m, win[2] + m, win[3] + m)
    cb = content_bbox(pcb, pads, items)
    if ob and cb:
        return (min(ob[0], cb[0]), min(ob[1], cb[1]), max(ob[2], cb[2]), max(ob[3], cb[3]))
    if ob or cb:
        return ob or cb
    pts = part_points(pcb)
    xs = [x for _r, x, _y in pts]; ys = [y for _r, _x, y in pts]
    return (min(xs) - 5, min(ys) - 5, max(xs) + 5, max(ys) + 5)


BLOCK_COLOURS = [(255, 200, 60), (90, 200, 255), (120, 255, 150), (255, 120, 200), (255, 150, 90),
                 (180, 160, 255), (110, 230, 230), (230, 230, 110)]
# a MASTER block (a schematic group) is drawn round its sub-blocks: paler, wider, further out
GROUP_COLOURS = [(245, 245, 245), (255, 190, 120), (140, 235, 255), (200, 255, 180), (255, 170, 220)]
GROUP_PAD_MM = 3.0     # how far a master frame stands off its sub-block frames
GROUP_GAP_MM = 30.0    # sub-blocks farther apart than this are separate clusters of the same master


def block_frames(pads: list[dict], plan: dict, pad_mm: float = 0.6, groups=None) -> list[dict]:
    """Every frame the picture draws, in MILLIMETRES: one per sub-block cluster, then one per
    schematic GROUP (the master) round the clusters of its members.

    Kept apart from the painting so the panel can serve the frames as data and switch them on and
    off over the raster (user, 2026-09-15: "give me the ability to turn off all boxes or some
    boxes"), and so the overlay and the baked picture can never disagree.
    """
    ext: dict[str, list[float]] = {}
    for p in pads:
        if p["geom"].is_empty:
            continue
        x0, y0, x1, y1 = p["geom"].bounds
        e = ext.get(p["ref"])
        ext[p["ref"]] = [x0, y0, x1, y1] if e is None else [min(e[0], x0), min(e[1], y0), max(e[2], x1), max(e[3], y1)]
    out: list[dict] = []
    sub_rects: dict[str, list[list[float]]] = {}
    for i, b in enumerate(plan.get("blocks") or []):
        members = [b["anchor"]] + [q["id"] for q in b.get("parts") or []]
        bx = [ext[m] for m in members if m in ext]
        if not bx:
            continue
        # a block torn across the board (a locked anchor on it, satellites staged off it) gets one
        # frame per cluster; distance is to the anchor's BOX, not its centre, or a 51 mm header's
        # own resistors read as 25 mm away from it
        ab = ext.get(b["anchor"], list(bx[0]))
        near = [e for e in bx if max(ab[0] - (e[0] + e[2]) / 2, (e[0] + e[2]) / 2 - ab[2], 0) < 20
                and max(ab[1] - (e[1] + e[3]) / 2, (e[1] + e[3]) / 2 - ab[3], 0) < 20]
        far = [e for e in bx if e not in near]
        col = BLOCK_COLOURS[i % len(BLOCK_COLOURS)]
        for cluster, tag in ((near, b["name"]), (far, b["name"] + " (rest)")):
            if not cluster:
                continue
            r = [min(e[0] for e in cluster) - pad_mm, min(e[1] for e in cluster) - pad_mm,
                 max(e[2] for e in cluster) + pad_mm, max(e[3] for e in cluster) + pad_mm]
            sub_rects.setdefault(b["name"], []).append(r)
            out.append({"n": tag, "lvl": "block", "blk": b["name"], "grp": b.get("group"),
                        "c": list(col), "r": [round(v, 3) for v in r]})
    for gi, g in enumerate(groups or []):
        rects = [r for bn in (g.get("blocks") or []) for r in sub_rects.get(bn, [])]
        for b in plan.get("blocks") or []:
            if b.get("group") == g.get("name"):
                rects += [r for r in sub_rects.get(b["name"], []) if r not in rects]
        if not rects:
            continue
        clusters: list[list[list[float]]] = []
        for r in rects:
            hit = [c for c in clusters
                   if any(math.hypot(max(q[0] - r[2], r[0] - q[2], 0.0),
                                     max(q[1] - r[3], r[1] - q[3], 0.0)) <= GROUP_GAP_MM for q in c)]
            if not hit:
                clusters.append([r])
                continue
            merged = [r] + [q for c in hit for q in c]
            for c in hit:
                clusters.remove(c)
            clusters.append(merged)
        col = GROUP_COLOURS[gi % len(GROUP_COLOURS)]
        title = g.get("title") or g.get("name") or "?"
        big = max(clusters, key=lambda c: len(c))
        for c in clusters:
            r = [min(q[0] for q in c) - GROUP_PAD_MM, min(q[1] for q in c) - GROUP_PAD_MM,
                 max(q[2] for q in c) + GROUP_PAD_MM, max(q[3] for q in c) + GROUP_PAD_MM]
            out.append({"n": title if c is big else f"{title} (part)", "lvl": "master",
                        "grp": g.get("name"), "c": list(col), "r": [round(v, 3) for v in r]})
    return out


def master_groups(board_dir: Path, pcbplan: dict) -> list[dict]:
    """The MASTER blocks to frame: the schematic's groups (plan.json) plus any board-only group
    pcbplan.json declares (a pair the schematic draws ungrouped but the layout treats as one
    unit, e.g. stratos2-comms-v2's bench buck + its enable gate). A schematic group wins a name
    clash, so a board-only entry can never re-title what the sheet already names."""
    gp = board_dir / "plan.json"
    groups = list((json.loads(gp.read_text(encoding="utf-8")).get("groups") or []) if gp.exists() else [])
    have = {g.get("name") for g in groups}
    return groups + [g for g in (pcbplan.get("groups") or []) if g.get("name") not in have]


def draw_blocks(img, view: View, pads: list[dict], plan: dict, pad_mm: float = 0.6, groups=None):
    """Paint what `block_frames` computes: a rectangle and a name round each block, and round each
    schematic group the frame of the MASTER block its sub-blocks belong to."""
    from PIL import ImageDraw, ImageFont
    s = view.s
    try:
        font = ImageFont.truetype("arial.ttf", max(10, int(1.6 * s)))
    except Exception:
        font = ImageFont.load_default()
    try:
        gfont = ImageFont.truetype("arialbd.ttf", max(12, int(2.3 * s)))
    except Exception:
        try:
            gfont = ImageFont.truetype("arial.ttf", max(12, int(2.3 * s)))
        except Exception:
            gfont = font
    ov = img.copy()
    d = ImageDraw.Draw(ov, "RGBA")
    for f in block_frames(pads, plan, pad_mm, groups):
        master = f["lvl"] == "master"
        col = tuple(f["c"])
        x0, y0, x1, y1 = f["r"]
        (px0, py0), (px1, py1) = view.px(x0, y0), view.px(x1, y1)
        d.rectangle([px0, py0, px1, py1], outline=col + (235 if master else 230,),
                    width=max(3 if master else 2, int((0.45 if master else 0.25) * s)))
        ft, tag = (gfont if master else font), f["n"]
        tw = d.textlength(tag, font=ft)
        th = ft.size * (1.35 if master else 1.3)
        # a master's name is CENTRED on its top edge and a sub-block's is left-aligned, so the two
        # levels do not write over each other where their frames nearly touch
        tx = ((px0 + px1) / 2 - tw / 2 - 5) if master else px0
        ty = py0 - th - (2 if master else 1)
        if ty < 0:
            ty = py1 + (2 if master else 1)
        pad = 10 if master else 6
        d.rectangle([tx, ty, tx + tw + pad, ty + th], fill=col + (235 if master else 200,))
        d.text((tx + pad / 2, ty + (2 if master else 1)), tag, fill=(10, 12, 16, 255), font=ft)
    return ov


def cropped_report(pcb: kd.Pcb, bbox) -> str:
    """What the FRAME leaves out, because a render cannot report its own missing content."""
    gone = []
    for ref, x, y in part_points(pcb):
        if not (bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]):
            gone.append(ref)
    if not gone:
        return ""
    return (f"{len(gone)} footprint(s) are OUTSIDE this frame and are NOT drawn: "
            + ", ".join(sorted(gone)[:10]) + (" ..." if len(gone) > 10 else ""))


def outside_report(pcb: kd.Pcb, pads=None, items=None) -> str:
    """Say what is outside the outline, because a render cannot say it for itself."""
    ob = outline_bbox(pcb)
    if not ob:
        return "no board outline yet"
    stray = []
    for ref, x, y in part_points(pcb):
        if not (ob[0] <= x <= ob[2] and ob[1] <= y <= ob[3]):
            stray.append(ref)
    if not stray:
        return ""
    return (f"{len(stray)} footprint(s) sit OUTSIDE the board outline and are drawn beyond it: "
            + ", ".join(sorted(stray)[:10]) + (" ..." if len(stray) > 10 else ""))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--source")
    ap.add_argument("--snapshot", nargs="?", const="auto", metavar="SNAPSHOT.json",
                    help="draw from a placement snapshot (kicadsnap / placescore --save JSON) instead of the "
                         ".kicad_pcb; bare = boards/<b>/<b>.snapshot.json. Pad shapes from the footprint cache "
                         "($AGENT_CACHE_DIR), checked against the snapshot's own pad centres")
    ap.add_argument("--geom", help="with --snapshot: a live-geom.json (segs/vias) to draw as tracks and vias")
    ap.add_argument("--layers", help="comma list of copper layers to draw (F.Cu,In1.Cu,In2.Cu,B.Cu); default all. Pads, the outline, holes and silk are always drawn -- hiding a layer hides its COPPER, not the board.")
    ap.add_argument("-o", "--out")
    ap.add_argument("--size", type=int, default=960)
    ap.add_argument("--ratsnest", action="store_true", help="draw the rat's nest of what the copper leaves unconnected")
    ap.add_argument("--window", help="x0,y0,x1,y1 in mm: frame exactly this box (a block in the gallery)")
    ap.add_argument("--frames-json", help="write the block/master frames (mm) and the exact mm->px map here, "
                                          "so a viewer can draw them OVER the raster and switch them off")
    ap.add_argument("--blocks", action="store_true",
                    help="frame and name every functional block of boards/<b>/pcbplan.json round its members")
    ap.add_argument("--fit", choices=("all", "outline", "near"), default="all",
                    help="all (default): frame the outline AND anything drawn outside it; "
                         "outline: frame the board only, cropping strays; "
                         f"near: the outline plus parts within {NEAR_MM:.0f} mm of it (the staging "
                         "area), farther strays reported in words only")
    a = ap.parse_args()
    p = kb.paths(a.board)
    if a.snapshot:
        snap_p = p["dir"] / f"{a.board}.snapshot.json" if a.snapshot == "auto" else Path(a.snapshot)
        if not snap_p.exists():
            print(f"no snapshot at {snap_p}")
            return 2
        pcb = SnapBoard(snap_p, geom=a.geom)
        pads = pcb.pads()
        items = pcb.items()
        rep = pcb.report()
        if rep:
            print(rep)
        print(f"snapshot: {len(pcb.parts)} part(s), {len(pads)} pad(s), {len(pcb.edges)} outline segment(s), "
              f"{len(pcb.holes)} hole(s), {len(items)} track/via item(s); frame {'y-down' if pcb.ydown else 'y-up, flipped'}")
    else:
        src = Path(a.source) if a.source else p["pcb"]
        pcb = kd.Pcb(src)
        copper = kb.copper_layers(pcb)
        pads = board_pads(pcb, copper)
        items = board_items(pcb, copper)
    if a.layers:
        # Hide a layer's COPPER, never the board: pads, outline, holes and silk
        # stay, or "show me In2 only" returns a picture nobody can place.
        want = {w.strip() for w in a.layers.split(",") if w.strip()}
        items = [it for it in items if set(it.get("layers") or []) & want]
        keep = [l for l in getattr(pcb, "copper", []) if l in want]
        if keep:
            try:
                pcb.copper = keep
            except Exception:                                # noqa: BLE001, S110
                pass
    if a.window:
        frame = tuple(float(v) for v in a.window.split(","))
    else:
        frame = board_bbox(pcb, a.fit, pads, items)
    # THE PICTURE TAKES THE FRAME'S SHAPE. A square canvas round a wide frame spends its pixels on
    # empty background and shrinks the board: the staging gallery is 229 x 84 mm, so 63 % of a
    # square render was blank and every part was drawn at the scale that waste allowed. --size is
    # the LONG side; the short side follows the frame. (The mm-per-pixel scale is unchanged, so a
    # View rebuilt from the same frame and the saved image's size still matches pixel for pixel.)
    fdx, fdy = max(frame[2] - frame[0], 1e-6), max(frame[3] - frame[1], 1e-6)
    if fdx >= fdy:
        vw, vh = a.size, max(200, int(round(a.size * fdy / fdx)))
    else:
        vw, vh = max(200, int(round(a.size * fdx / fdy))), a.size
    view = View(frame, vw, vh)
    note = outside_report(pcb, pads, items)
    if note:
        print(note)
    gone = cropped_report(pcb, frame)
    if gone:
        print(gone + (f"  -- the frame is --fit {a.fit}" if not a.window else "  -- the frame is --window"))
    rats = None
    if a.ratsnest:
        conn = Connectivity(pads, items)
        for j in range(len(items)):
            conn.add(j)
        rats = full_ratsnest(pads, conn)
        print(f"rat's nest: {len(rats)} line(s) left")
    img = draw(pcb, view, pads=pads, items=items, rats=rats)
    if a.blocks:
        plan_p = p["dir"] / "pcbplan.json"
        if plan_p.exists():
            import json as _json
            pplan = _json.loads(plan_p.read_text(encoding="utf-8"))
            img = draw_blocks(img, view, pads, pplan, groups=master_groups(p["dir"], pplan))
        else:
            print("--blocks: no pcbplan.json for this board; frames skipped")
    if a.frames_json:
        import json as _json
        plan_p = p["dir"] / "pcbplan.json"
        gp = p["dir"] / "plan.json"
        fr = []
        if plan_p.exists():
            pplan = _json.loads(plan_p.read_text(encoding="utf-8"))
            fr = block_frames(pads, pplan, groups=master_groups(p["dir"], pplan))
        Path(a.frames_json).write_text(_json.dumps({
            "img": [view.w, view.h], "s": view.s, "ox": view.ox, "oy": view.oy, "frames": fr}), encoding="utf-8")
        print(f"{len(fr)} frame(s) -> {a.frames_json}")
    out = Path(a.out) if a.out else Path(".tmp") / f"{a.board}-view.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
