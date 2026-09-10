#!/usr/bin/env python3
"""outlinegen_k.py -- board outline + mounting holes written into a `.kicad_pcb`
(Edge.Cuts lines/arcs and KiCad `MountingHole` footprints), all LOCKED: under the lock
contract they are the human's decision, pcbplace_k refuses to move them and pcbfloor
treats the outline as the envelope and the holes as keep-outs (kicadsnap already reports
every locked NPTH pad >= 2 mm as `mounting_holes_mm`).

    python outlinegen_k.py --board <b> --rect 100x80                          # dry run
    python outlinegen_k.py --board <b> --rect 100x80 --at 0,0 --apply
    python outlinegen_k.py --board <b> --rect 100x80 --radius 3 --holes-in-corners 3.2 --margin 5 --apply
    python outlinegen_k.py --board <b> --rect 60x40 --hole 5,5,3.2 --hole 55,5,3.2 --apply
    python outlinegen_k.py --board <b> --status
    python outlinegen_k.py --board <b> --clear --apply                        # remove what this tool drew

All dimensions mm, KiCad board frame (y DOWN). --at is the TOP-LEFT corner (default 0,0;
`--at fit` keeps the parts' bounding box centred with a 3 mm margin). Holes are given relative to
that corner. Radiused corners are real `gr_arc`s (KiCad has them; the EasyEDA tool had to fake
them with polylines). Holes use `MountingHole:MountingHole_<d>mm[_M<n>]` from the installed KiCad
library when one exists for that diameter, else a generated single-NPTH-pad footprint; `--plated
--net GND` picks the `_Pad` variant and nets it.

Verification: the written board is re-read (segment count, closure of the outline ring) and
`kicad-cli pcb drc` must report no `invalid_outline`.
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
import kicadpcb as kp  # noqa: E402
from kicaddoc import S, Sym  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LINE_W = 0.1
GEN_TAG = "outlinegen_k"   # written into a (property) on holes / not needed on graphics: locked Edge.Cuts is ours


def pcb_path(board: str) -> Path:
    return kicadlib.board_dir(board) / f"{board}.kicad_pcb"


def edge_items(pcb: kd.Pcb) -> list[list]:
    return [g for g in pcb.graphics("Edge.Cuts")]


def hole_footprints(pcb: kd.Pcb) -> list[list]:
    return [fp for fp in pcb.footprints() if kd.prop(fp, GEN_TAG) is not None]


def parts_bbox(pcb: kd.Pcb) -> tuple[float, float, float, float] | None:
    xs, ys = [], []
    for fp in pcb.footprints():
        if kd.prop(fp, GEN_TAG) is not None:
            continue
        for p in kp.footprint_pads_world(fp):
            xs += [p["wx"] - p["w"] / 2, p["wx"] + p["w"] / 2]
            ys += [p["wy"] - p["h"] / 2, p["wy"] + p["h"] / 2]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def rect_ring(x0: float, y0: float, w: float, h: float, r: float) -> list[tuple]:
    """Edge.Cuts primitives for a rectangle at top-left (x0,y0), optional corner radius.
    Returns [("line", (ax, ay), (bx, by)) | ("arc", start, mid, end)] in KiCad's y-down frame."""
    x1, y1 = x0 + w, y0 + h
    if r <= 0:
        return [("line", (x0, y0), (x1, y0)), ("line", (x1, y0), (x1, y1)),
                ("line", (x1, y1), (x0, y1)), ("line", (x0, y1), (x0, y0))]
    k = r * (1 - math.sqrt(0.5))  # mid-arc inset from the corner along each axis
    return [
        ("line", (x0 + r, y0), (x1 - r, y0)),
        ("arc", (x1 - r, y0), (x1 - k, y0 + k), (x1, y0 + r)),
        ("line", (x1, y0 + r), (x1, y1 - r)),
        ("arc", (x1, y1 - r), (x1 - k, y1 - k), (x1 - r, y1)),
        ("line", (x1 - r, y1), (x0 + r, y1)),
        ("arc", (x0 + r, y1), (x0 + k, y1 - k), (x0, y1 - r)),
        ("line", (x0, y1 - r), (x0, y0 + r)),
        ("arc", (x0, y0 + r), (x0 + k, y0 + k), (x0 + r, y0)),
    ]


def edge_node(kind: str, *pts) -> list:
    if kind == "line":
        (ax, ay), (bx, by) = pts
        n = S("gr_line", S("start", round(ax, 4), round(ay, 4)), S("end", round(bx, 4), round(by, 4)))
    else:
        (ax, ay), (mx, my), (bx, by) = pts
        n = S("gr_arc", S("start", round(ax, 4), round(ay, 4)), S("mid", round(mx, 4), round(my, 4)),
              S("end", round(bx, 4), round(by, 4)))
    n += [S("stroke", S("width", LINE_W), S("type", Sym("solid"))), S("layer", "Edge.Cuts"),
          S("locked", Sym("yes")), S("uuid", kd.new_uuid())]
    return n


def hole_lib_id(d: float, plated: bool) -> str | None:
    fplib = kp.FootprintLib()
    thread = {2.2: "M2", 2.5: "M2", 2.7: "M2.5", 3.2: "M3", 4.3: "M4", 5.3: "M5", 6.4: "M6"}
    name = f"MountingHole_{d:g}mm"
    cands = [f"MountingHole:{name}_{thread[d]}" if d in thread else None, f"MountingHole:{name}"]
    if plated:
        cands = [(c + "_Pad") for c in cands if c] + cands
    for c in cands:
        if not c:
            continue
        try:
            fplib.path(c)
            return c
        except FileNotFoundError:
            pass
    return None


def generated_hole(d: float, plated: bool) -> list:
    """A one-pad footprint when the KiCad library has no MountingHole of that diameter."""
    pad_d = round(d + (2.0 if plated else 0.0), 3)
    pad = S("pad", "1" if plated else "", Sym("thru_hole") if plated else Sym("np_thru_hole"), Sym("circle"),
            S("at", 0, 0), S("size", pad_d, pad_d), S("drill", d),
            S("layers", "*.Cu", "*.Mask") if plated else S("layers", "*.Cu", "*.Mask"))
    fp = S("footprint", f"outlinegen:MountingHole_{d:g}mm", S("layer", "F.Cu"),
           S("attr", Sym("exclude_from_pos_files"), Sym("exclude_from_bom")),
           S("fp_circle", S("center", 0, 0), S("end", pad_d / 2 + 0.25, 0),
             S("stroke", S("width", 0.1), S("type", Sym("solid"))), S("fill", Sym("no")), S("layer", "F.CrtYd")),
           pad)
    return fp


def draw(pcb: kd.Pcb, x0: float, y0: float, w: float, h: float, r: float, holes: list[tuple], plated: bool, net: str | None) -> tuple[int, int]:
    n_edges = 0
    for kind, *pts in rect_ring(x0, y0, w, h, r):
        pcb.root.append(edge_node(kind, *pts))
        n_edges += 1
    fplib = kp.FootprintLib()
    builder = kp.BoardBuilder(copper_layers=2, fplib=fplib)
    for i, (hx, hy, hd) in enumerate(holes, 1):
        lib_id = hole_lib_id(hd, plated)
        node = fplib.node(lib_id) if lib_id else generated_hole(hd, plated)
        ref = f"H{i}"
        pad_nets = {}
        if plated and net:
            for p in kd.all_(node, "pad"):
                pad_nets[str(p[1])] = net
        fp = builder.place(lib_id or node[1], ref, round(x0 + hx, 4), round(y0 + hy, 4), 0, "F.Cu",
                           value=f"MountingHole {hd:g} mm", pad_nets=pad_nets,
                           fields={GEN_TAG: "hole"}, node=node, locked=True)
        builder.root.remove(fp)
        # hide reference/value text so silk stays clean around the hole
        for pr in kd.all_(fp, "property"):
            if pr[1] in ("Reference", "Value"):
                kd._set_hide(pr, True)
        # a hole has no schematic symbol: `board_only` is KiCad's own "not in schematic" flag,
        # without it `drc --schematic-parity` reports every hole as an extra_footprint (seen 2026-09-10)
        attr = kd.first(fp, "attr")
        if attr is None:
            attr = S("attr")
            fp.insert(fp.index(kd.first(fp, "at")) + 1, attr)
        for flag in ("board_only", "exclude_from_pos_files", "exclude_from_bom"):
            if not any(str(x) == flag for x in kd.atoms(attr)):
                attr.append(Sym(flag))
        pcb.root.append(fp)
    return n_edges, len(holes)


def ring_closed(pcb: kd.Pcb, tol: float = 0.01) -> tuple[bool, int]:
    ends: dict[tuple, int] = {}
    n = 0
    for g in edge_items(pcb):
        t = kd.tag(g)
        if t not in ("gr_line", "gr_arc"):
            continue
        n += 1
        for tag in ("start", "end"):
            v = kd.atoms(kd.first(g, tag))
            key = (round(float(v[0]) / tol) * tol, round(float(v[1]) / tol) * tol)
            ends[key] = ends.get(key, 0) + 1
    return (n > 0 and all(c == 2 for c in ends.values())), n


def cmd_status(pcb: kd.Pcb) -> None:
    closed, n = ring_closed(pcb)
    holes = hole_footprints(pcb)
    bb = parts_bbox(pcb)
    print(f"Edge.Cuts: {n} primitive(s), ring {'closed' if closed else 'NOT closed'}; "
          f"{len(holes)} mounting hole(s) drawn by this tool; parts bbox "
          f"{tuple(round(v, 2) for v in bb) if bb else 'none'}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--rect", help="WxH mm")
    ap.add_argument("--at", default="0,0", help="top-left corner x,y mm, or `fit`")
    ap.add_argument("--radius", type=float, default=0.0)
    ap.add_argument("--hole", action="append", default=[], help="X,Y,DIA mm relative to the top-left corner")
    ap.add_argument("--holes-in-corners", type=float, metavar="DIA")
    ap.add_argument("--margin", type=float, default=5.0)
    ap.add_argument("--plated", action="store_true")
    ap.add_argument("--net", help="net for plated holes")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--clear", action="store_true")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    path = pcb_path(a.board)
    pcb = kd.Pcb(path)
    if a.status:
        cmd_status(pcb)
        return 0
    if a.clear:
        edges = edge_items(pcb)
        holes = hole_footprints(pcb)
        print(f"{'deleting' if a.apply else 'would delete'} {len(edges)} Edge.Cuts item(s) and {len(holes)} hole footprint(s)")
        if a.apply:
            for n in edges + holes:
                pcb.root.remove(n)
            pcb.save(path)
        return 0
    if not a.rect:
        sys.exit("give --rect WxH (or --status / --clear)")
    w, h = (float(v) for v in a.rect.lower().split("x"))
    if a.at == "fit":
        bb = parts_bbox(pcb)
        if not bb:
            sys.exit("--at fit needs parts on the board")
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        x0, y0 = cx - w / 2, cy - h / 2
        if bb[2] - bb[0] + 6 > w or bb[3] - bb[1] + 6 > h:
            print(f"WARNING: parts span {bb[2]-bb[0]:.1f}x{bb[3]-bb[1]:.1f} mm; the outline {w}x{h} leaves under 3 mm margin")
    else:
        x0, y0 = (float(v) for v in a.at.split(","))
    holes = [tuple(float(v) for v in s.split(",")) for s in a.hole]
    if a.holes_in_corners:
        d, m = a.holes_in_corners, a.margin
        holes += [(m, m, d), (w - m, m, d), (m, h - m, d), (w - m, h - m, d)]
    closed, n_exist = ring_closed(pcb)
    if n_exist:
        sys.exit(f"an outline already exists ({n_exist} Edge.Cuts items) -- run --clear --apply first, or edit it in KiCad")
    print(f"outline {w:g}x{h:g} mm at top-left ({x0:.2f},{y0:.2f}), radius {a.radius:g}"
          + (f", {len(holes)} hole(s)" if holes else ""))
    for hx, hy, hd in holes:
        lib = hole_lib_id(hd, a.plated)
        print(f"  hole d={hd:g} at ({x0+hx:.2f},{y0+hy:.2f})  {lib or 'generated footprint'}{' net ' + a.net if a.plated and a.net else ''}")
    if not a.apply:
        print("dry run -- add --apply")
        return 0
    ne, nh = draw(pcb, x0, y0, w, h, a.radius, holes, a.plated, a.net)
    pcb.save(path)
    pcb2 = kd.Pcb(path)
    closed, n = ring_closed(pcb2)
    if not closed or n != ne:
        sys.exit(f"VERIFY FAILED: {n} Edge.Cuts items re-read (wanted {ne}), ring {'closed' if closed else 'open'}")
    from kicadcli import KicadCli
    rep = KicadCli().drc(path)
    bad = [v for v in rep.violations if v.type == "invalid_outline"]
    print(f"wrote {ne} edge item(s) + {nh} hole(s); ring closed; DRC invalid_outline: {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
