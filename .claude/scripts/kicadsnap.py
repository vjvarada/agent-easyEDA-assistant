#!/usr/bin/env python3
"""kicadsnap.py -- snapshot producers: a `.kicad_pcb` -> the JSON contracts the offline gates read.

The 26 offline placement/routing tools (placescore, routability, viaspace, escapecheck,
xtalcheck, plancheck, routecheck, gridroute, pcbfloor, pcblayout, pcbopt, rowlay, tryplace,
...) never talk to an EDA app: they read a handful of JSON snapshots that the EasyEDA
bridge used to produce. This module produces the SAME snapshots from a KiCad board file,
so those tools run unchanged on the KiCad fork:

    snapshot(pcb)        -> placescore's `snap` dict   (--save / --from schema)
    all_pads(pcb)        -> .tmp/all-pads.json          (plancheck / gridroute pad table)
    live_geom(pcb)       -> .tmp/live-geom.json         (routecheck pads/segs/vias)
    metrics_cache(pcb)   -> $AGENT_CACHE_DIR/footprint-metrics.json + footprint-transform.json
                            (pcbmetrics schema: pads local, pad_extent_mm, body_mm from
                             F.Fab, body_poly_mm, courtyard_mm from F.CrtYd)

Units: mm, board space y-DOWN, exactly as KiCad stores them. EasyEDA layer ids are kept
for the consumers that switch on them: 1 = F.Cu (TOP), 2 = B.Cu (BOTTOM), 15/16 = In1/In2.

Transform recorded for pcbmetrics/placescore: local (library frame, y-down) -> board:
`mirror-y-before/ydown_cw` -- KiCad's bottom-side flip negates local y BEFORE the
rotation and the rotation is `[[cos, sin], [-sin, cos]]` in the y-down frame (E2b:
0.0000 mm residual on 30 pads over 5 rotations x 2 sides; E2c: the flip rule read back
from an IPC-flipped footprint).

    python kicadsnap.py <board.kicad_pcb> [--all] [--snapshot out.json] [--pads] [--geom] [--cache]
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadpcb as kp  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LAYER_ID = {"F.Cu": 1, "B.Cu": 2, "In1.Cu": 15, "In2.Cu": 16, "In3.Cu": 17, "In4.Cu": 18}
CACHE_DIR = Path(os.environ.get("AGENT_CACHE_DIR") or (Path(__file__).resolve().parent / "cache-kicad"))
KICAD_TRANSFORM = {"axis": "y", "order": "before", "sense": "ydown_cw"}


def _shape_token(shape: str) -> str:
    """KiCad pad shape -> the EasyEDA token the consumers switch on."""
    return {"circle": "ELLIPSE", "oval": "OVAL", "rect": "RECT", "roundrect": "RECT", "trapezoid": "RECT",
            "custom": "POLYGON", "chamfered_rect": "RECT"}.get(shape, "RECT")


def _pad_hole(p: dict) -> bool:
    return p["kind"] in ("thru_hole", "np_thru_hole")


def _pad_layer_id(p: dict, fp_layer: str) -> int:
    if _pad_hole(p):
        return 1
    for l in p["layers"]:
        if l in LAYER_ID:
            return LAYER_ID[l]
        if l == "*.Cu":
            return 1
    return LAYER_ID.get(fp_layer, 1)


def _poly_bbox(node: list) -> tuple[float, float, float, float] | None:
    """bbox of an fp_line/fp_rect/fp_circle/fp_arc/fp_poly node (local frame)."""
    t = kd.tag(node)
    pts = []
    if t in ("fp_line", "fp_rect"):
        pts += [tuple(kd.atoms(kd.first(node, "start"))[:2]), tuple(kd.atoms(kd.first(node, "end"))[:2])]
    elif t == "fp_circle":
        c = kd.atoms(kd.first(node, "center"))[:2]
        e = kd.atoms(kd.first(node, "end"))[:2]
        r = ((c[0] - e[0]) ** 2 + (c[1] - e[1]) ** 2) ** 0.5
        pts += [(c[0] - r, c[1] - r), (c[0] + r, c[1] + r)]
    elif t == "fp_arc":
        for k in ("start", "mid", "end"):
            pts.append(tuple(kd.atoms(kd.first(node, k))[:2]))
    elif t == "fp_poly":
        pp = kd.first(node, "pts")
        pts += [tuple(kd.atoms(xy)[:2]) for xy in kd.all_(pp, "xy")] if pp else []
    if not pts:
        return None
    xs, ys = [float(p[0]) for p in pts], [float(p[1]) for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _layer_bbox(fp: list, layer: str) -> tuple[float, float, float, float] | None:
    boxes = [b for b in (_poly_bbox(n) for n in kd.Footprint(root=fp).layer_shapes(layer)) if b]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _layer_ring(fp: list, layer: str) -> list[list[float]] | None:
    """A closed ring from the layer's line/rect/poly segments if they form one loop."""
    segs = []
    for n in kd.Footprint(root=fp).layer_shapes(layer):
        t = kd.tag(n)
        if t == "fp_line":
            a = tuple(kd.atoms(kd.first(n, "start"))[:2]); b = tuple(kd.atoms(kd.first(n, "end"))[:2])
            segs.append((a, b))
        elif t == "fp_rect":
            x0, y0 = kd.atoms(kd.first(n, "start"))[:2]; x1, y1 = kd.atoms(kd.first(n, "end"))[:2]
            return [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
        elif t == "fp_poly":
            pp = kd.first(n, "pts")
            ring = [[float(a) for a in kd.atoms(xy)[:2]] for xy in kd.all_(pp, "xy")]
            if ring and ring[0] != ring[-1]:
                ring.append(ring[0])
            return ring
        elif t == "fp_arc":
            a = tuple(kd.atoms(kd.first(n, "start"))[:2]); b = tuple(kd.atoms(kd.first(n, "end"))[:2])
            segs.append((a, b))  # chord; bbox users only
    if not segs:
        return None
    # chain segments by shared endpoints
    q = lambda p: (round(float(p[0]), 4), round(float(p[1]), 4))
    segs = [(q(a), q(b)) for a, b in segs]
    ring = [segs[0][0], segs[0][1]]
    used = {0}
    while len(used) < len(segs):
        tail = ring[-1]
        found = False
        for i, (a, b) in enumerate(segs):
            if i in used:
                continue
            if a == tail:
                ring.append(b); used.add(i); found = True; break
            if b == tail:
                ring.append(a); used.add(i); found = True; break
        if not found:
            return None
    if ring[0] != ring[-1]:
        return None
    return [[x, y] for x, y in ring]


# --------------------------------------------------------------------------- producers


def snapshot(pcb_path: str | os.PathLike) -> dict:
    board = kd.Pcb(pcb_path)
    holes = []
    comps = []
    for fp in board.footprints():
        info = kp.footprint_info(fp)
        pads = []
        for p in kp.footprint_pads_world(fp):
            if p["kind"] == "np_thru_hole" and not p["net"] and p["drill"] and float(p["drill"][0]) >= 2.0:
                holes.append([p["wx"], p["wy"], round(float(p["drill"][0]), 4)])
            w, h = p["w"], p["h"]
            pads.append({"n": p["number"], "net": (p["net"][1] if p["net"] else ""),
                         "at_mm": [p["wx"], p["wy"]], "w_mm": round(w, 4), "h_mm": round(h, 4),
                         "rot_deg": p["rot"], "shape": _shape_token(p["shape"]),
                         "hole": _pad_hole(p)})
        if pads and all(p["hole"] and not p["net"] for p in pads):
            # a bare mounting-hole footprint (MountingHole:*, outlinegen_k) is not a COMPONENT
            # to the placement gates -- in EasyEDA a hole was a standalone NPTH pad, and treating
            # it as a part made placescore report it clashing with its own hole (555, 2026-09-10)
            continue
        comps.append({
            "des": info["ref"], "at_mm": [round(info["x"], 4), round(info["y"], 4)],
            "rot": info["rot"], "layer": LAYER_ID.get(info["layer"], 1), "lock": info["locked"],
            "footprint": info["lib_id"], "footprint_name": info["lib_id"].split(":")[-1],
            "value": info["value"], "pads": pads,
        })
    outline = []
    for g in board.graphics("Edge.Cuts"):
        t = kd.tag(g)
        if t == "gr_line":
            a = kd.atoms(kd.first(g, "start")); b = kd.atoms(kd.first(g, "end"))
            outline.append([round(float(a[0]), 4), round(float(a[1]), 4), round(float(b[0]), 4), round(float(b[1]), 4)])
        elif t == "gr_rect":
            x0, y0 = [float(v) for v in kd.atoms(kd.first(g, "start"))[:2]]
            x1, y1 = [float(v) for v in kd.atoms(kd.first(g, "end"))[:2]]
            for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
                outline.append([a[0], a[1], b[0], b[1]])
        elif t == "gr_arc":
            a = kd.atoms(kd.first(g, "start")); m = kd.atoms(kd.first(g, "mid")); b = kd.atoms(kd.first(g, "end"))
            outline.append([float(a[0]), float(a[1]), float(m[0]), float(m[1])])
            outline.append([float(m[0]), float(m[1]), float(b[0]), float(b[1])])
        elif t == "gr_poly":
            pp = kd.first(g, "pts")
            pts = [[float(v) for v in kd.atoms(xy)[:2]] for xy in kd.all_(pp, "xy")] if pp else []
            for i in range(len(pts)):
                a, b = pts[i], pts[(i + 1) % len(pts)]
                outline.append([a[0], a[1], b[0], b[1]])
    # standalone mounting holes drawn as footprint-less pads do not exist in KiCad; a
    # MountingHole footprint's NPTH pad is captured above.
    return {"doc": {"type": "kicad_pcb", "path": str(Path(pcb_path).resolve()), "version": board.version},
            "captured": time.strftime("%Y-%m-%dT%H:%M:%S"), "units": "mm", "frame": "y-down",
            "mounting_holes_mm": holes, "components": comps, "outline_segments_mm": outline}


def all_pads(pcb_path: str | os.PathLike) -> list[dict]:
    board = kd.Pcb(pcb_path)
    out = []
    for fp in board.footprints():
        info = kp.footprint_info(fp)
        for p in kp.footprint_pads_world(fp):
            out.append({"des": info["ref"], "n": p["number"], "net": (p["net"][1] if p["net"] else ""),
                        "x_mm": p["wx"], "y_mm": p["wy"], "w_mm": round(p["w"], 4), "h_mm": round(p["h"], 4),
                        "rot_deg": p["rot"],  # absolute in the file
                        "shape": _shape_token(p["shape"]), "hole": _pad_hole(p),
                        "layer": _pad_layer_id(p, info["layer"])})
    return out


def live_geom(pcb_path: str | os.PathLike) -> dict:
    board = kd.Pcb(pcb_path)
    pads = []
    for fp in board.footprints():
        info = kp.footprint_info(fp)
        for p in kp.footprint_pads_world(fp):
            w, h = p["w"], p["h"]
            rot = p["rot"] % 180
            if abs(rot - 90) < 1:
                w, h = h, w
            pads.append({"net": (p["net"][1] if p["net"] else ""), "x": p["wx"], "y": p["wy"],
                         "hx": round(w / 2, 4), "hy": round(h / 2, 4), "layer": _pad_layer_id(p, info["layer"]),
                         "hole": _pad_hole(p), "round": p["shape"] == "circle" and abs(w - h) < 1e-6})
    segs = []
    for s in board.segments():
        a = kd.atoms(kd.first(s, "start")); b = kd.atoms(kd.first(s, "end"))
        net = kd.first(s, "net"); lay = kd.first(s, "layer")[1]
        segs.append({"net": _net_name(board, net), "layer": LAYER_ID.get(lay, 1),
                     "a": (float(a[0]), float(a[1])), "b": (float(b[0]), float(b[1])),
                     "hw": float(kd.first(s, "width")[1]) / 2})
    vias = []
    for v in board.vias():
        at = kd.atoms(kd.first(v, "at")); net = kd.first(v, "net")
        vias.append({"net": _net_name(board, net), "x": float(at[0]), "y": float(at[1]),
                     "r": float(kd.first(v, "size")[1]) / 2})
    return {"pads": pads, "segs": segs, "vias": vias}


def _net_name(board: kd.Pcb, net_node: list | None) -> str:
    if not net_node:
        return ""
    v = net_node[1]
    if isinstance(v, str):
        return v
    return board.nets().get(int(v), "")


def metrics_cache(pcb_path: str | os.PathLike, margin_note: str = "IPC-7351B Level B 0.25 mm") -> dict:
    """pcbmetrics-schema cache from the footprints embedded in a board (local frame)."""
    board = kd.Pcb(pcb_path)
    fps: dict[str, dict] = {}
    for fp in board.footprints():
        info = kp.footprint_info(fp)
        key = info["lib_id"]
        # bottom-side footprints are stored flipped; un-flip to the library frame
        node = kd._deepcopy(fp)
        if info["layer"] == "B.Cu":
            kp.flip_to_bottom(node)  # the flip is an involution
        f = kd.Footprint(root=node)
        pads = []
        for p in f.pads():
            # board pad angles are absolute -> back to the library frame
            lib_rot = (p["rot"] - (-info["rot"] if info["layer"] == "B.Cu" else info["rot"])) % 360
            pads.append({"n": p["number"], "at_mm": [round(p["x"], 4), round(p["y"], 4)],
                         "w_mm": round(p["w"], 4), "h_mm": round(p["h"], 4), "rot_deg": lib_rot,
                         "shape": _shape_token(p["shape"]),
                         "hole_mm": (round(max(float(v) for v in p["drill"] if not isinstance(v, str) and not hasattr(v, "startswith")), 4)
                                if p["drill"] and any(not hasattr(v, "startswith") for v in p["drill"]) else None),   # (drill 1.1) or (drill oval 1.1 1.7)
                         "kind": p["kind"]})
        if pads:
            ext = [min(p["at_mm"][0] - _hw(p)[0] for p in pads), min(p["at_mm"][1] - _hw(p)[1] for p in pads),
                   max(p["at_mm"][0] + _hw(p)[0] for p in pads), max(p["at_mm"][1] + _hw(p)[1] for p in pads)]
        else:
            ext = [0, 0, 0, 0]
        fab = _layer_bbox(node, "F.Fab")
        crt = _layer_bbox(node, "F.CrtYd")
        silk = _layer_bbox(node, "F.SilkS")
        ring = _layer_ring(node, "F.Fab")
        # THE BODY IS THE LAYER THAT DRAWS THE PACKAGE, and on JLC2KiCadLib footprints that is
        # rarely F.Fab: a QFN/PowerPAK carries only a pin-1 circle there (a 0.25 mm "body" off in a
        # corner), and a TH choke has no F.Fab at all while its F.CrtYd wraps the PINS only
        # (n600 L1: 7.8 x 17.8 mm courtyard around a 28.8 x 17.4 mm can -- the controller QFN was
        # placed under it and every gate read clean). So: F.Fab counts only when it is body-sized
        # (covers the pad extent's centre and at least half its area); otherwise the silkscreen
        # outline, which EasyEDA-derived footprints draw as the package; and the courtyard grows
        # to the body when the vendor's F.CrtYd is smaller than the part itself.
        def _area(b):
            return max(0.0, (b[2] - b[0]) * (b[3] - b[1]))
        cx, cy = (ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2
        body, body_from = None, "none"
        if fab and fab[0] <= cx <= fab[2] and fab[1] <= cy <= fab[3] and _area(fab) >= 0.5 * _area(ext):
            body, body_from = fab, "fab"
        elif silk and _area(silk) >= 0.8 * _area(ext) and silk[0] <= cx <= silk[2] and silk[1] <= cy <= silk[3]:
            body, body_from = silk, "silk"
            if ring is None:
                ring = _layer_ring(node, "F.SilkS")
        if crt and body:
            crt = (min(crt[0], body[0]), min(crt[1], body[1]), max(crt[2], body[2]), max(crt[3], body[3]))
        entry = fps.get(key)
        if entry is None:
            entry = {"name": key.split(":")[-1], "uuid": key, "lib_id": key, "pads": pads,
                     "pad_extent_mm": [round(v, 4) for v in ext], "pad_count": len(pads),
                     "api_bbox_mm": [round(v, 4) for v in (crt or body or ext)],
                     "courtyard_mm": [round(v, 4) for v in crt] if crt else None,
                     "body_mm": [round(v, 4) for v in body] if body else None,
                     "body_source": "shape" if body else "none", "body_from": body_from,
                     "body_poly_mm": ring, "models": f.models(),
                     "measured_from": info["ref"], "instances": 0, "max_instance_deviation_mm": 0.0}
            fps[key] = entry
        entry["instances"] += 1
    return {"transform": kp_cand_name(), "doc": str(Path(pcb_path).resolve()), "units": "mm",
            "frame": "kicad y-down local; margin note: " + margin_note, "footprints": fps}


def _hw(p: dict) -> tuple[float, float]:
    w, h = p["w_mm"], p["h_mm"]
    if p["rot_deg"] % 180 == 90:
        w, h = h, w
    return w / 2, h / 2


def kp_cand_name() -> str:
    c = KICAD_TRANSFORM
    return f"mirror-{c['axis']}-{c['order']}/{c['sense']}"


def write_cache(cache: dict, cache_dir: Path = CACHE_DIR) -> tuple[Path, Path]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    m = cache_dir / "footprint-metrics.json"
    t = cache_dir / "footprint-transform.json"
    m.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    t.write_text(json.dumps({"fitted": KICAD_TRANSFORM, "name": kp_cand_name(),
                             "source": "kicadpcb.py --experiment pcbframes (E2b) + E2c flip", "residual_mm": 0.0}, indent=1),
                 encoding="utf-8")
    return m, t


def _main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("pcb")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--snapshot", metavar="OUT")
    ap.add_argument("--pads", action="store_true", help="write .tmp/all-pads.json")
    ap.add_argument("--geom", action="store_true", help="write .tmp/live-geom.json")
    ap.add_argument("--cache", action="store_true", help=f"write {CACHE_DIR}/footprint-metrics.json")
    a = ap.parse_args()
    if a.all or a.snapshot:
        snap = snapshot(a.pcb)
        out = Path(a.snapshot or ".tmp/kicad-snapshot.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(snap, indent=1), encoding="utf-8")
        print(f"snapshot: {len(snap['components'])} components, {sum(len(c['pads']) for c in snap['components'])} pads, "
              f"{len(snap['outline_segments_mm'])} outline segments, {len(snap['mounting_holes_mm'])} holes -> {out}")
    if a.all or a.pads:
        pads = all_pads(a.pcb)
        Path(".tmp").mkdir(exist_ok=True)
        Path(".tmp/all-pads.json").write_text(json.dumps(pads), encoding="utf-8")
        print(f"all-pads: {len(pads)} pads -> .tmp/all-pads.json")
    if a.all or a.geom:
        g = live_geom(a.pcb)
        Path(".tmp").mkdir(exist_ok=True)
        Path(".tmp/live-geom.json").write_text(json.dumps(g), encoding="utf-8")
        print(f"live-geom: {len(g['pads'])} pads, {len(g['segs'])} segments, {len(g['vias'])} vias -> .tmp/live-geom.json")
    if a.all or a.cache:
        c = metrics_cache(a.pcb)
        m, t = write_cache(c)
        bodies = sum(1 for e in c["footprints"].values() if e["body_mm"])
        rings = sum(1 for e in c["footprints"].values() if e["body_poly_mm"])
        print(f"cache: {len(c['footprints'])} footprints ({bodies} with F.Fab body, {rings} with ring) -> {m}; transform {kp_cand_name()} -> {t}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
