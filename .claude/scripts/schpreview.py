"""Offline SVG preview of a schgen IR -- review the sheet BEFORE it is drawn.

Renders the exact geometry schgen will produce (same auto_stub + MST router +
port/flag orientation code, imported from schgen) using cache-predicted pin
positions instead of live ones, so the preview needs no bridge and no EasyEDA.
Pin positions come from the symbol-metrics cache rotated with the measured
CLOCKWISE rotation convention (schlayout.rot_point).

Usage:
  python .claude/scripts/schpreview.py boards/<b>/ir.json [-o out.svg]
                                       [--pinmap boards/<b>/pinmap.json]

Writes <ir-dir>/layout-preview.svg by default. Open it in VS Code or any
browser; regenerate + refresh to iterate. Pin names render when a pinmap
(lcsc -> pins [[num, name, x, y], ...]) is given or found next to the IR.
"""
import argparse
import html
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import schartwork                                # noqa: E402
import schgen                                    # noqa: E402
import schlayout                                 # noqa: E402
from schlayout import load_cache, rot_point      # noqa: E402

PIN_FONT = 6
NET_FONT = 7
DES_FONT = 11
FRAME_FONT = 15
_PDIR = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def synth_placed(parts: list[dict], cache: dict) -> list[dict]:
    """Predict absolute pin coords + exit dirs the way create() places them.

    Pin exit rotation rotates WITH the part; part rotation is clockwise, so
    the placed exit angle is (pindir - part_rot) % 360 (verified against the
    live rot-90 resistor probe)."""
    placed = []
    for p in parts:
        # mirror is applied in the symbol's LOCAL frame, before rotation --
        # verified against the live sheet (schlayout.mirrored). Reading the
        # cache entry raw here put every mirrored part's pins 20-40 units
        # from where EasyEDA actually drew them.
        entry = schlayout.sym(cache, p)
        rot = p.get("rot", 0)
        dirs = entry.get("pindirs") or {}
        pins = {}
        for num, pv in entry["pins"].items():
            rx, ry = rot_point(pv[0], pv[1], rot)
            pd = dirs.get(num)
            if pd is not None:
                pins[num] = (p["x"] + rx, p["y"] + ry, (pd - rot) % 360)
            else:
                pins[num] = (p["x"] + rx, p["y"] + ry)
        # the symbol BODY as an absolute axis-aligned box, next to the pins: every placer
        # stage in schgen (route cost, marker repair, collector rails, junction spurs) used
        # to model a part as its pin cloud + 10, while schcheck judges against this body --
        # a SOT-23 body runs 24.5 units past its drain/source pins, so a rail and a spur
        # port landed in that gap on stratos2-comms (2026-09-17) with the placer saying clean
        bc = body_corners(p, cache)
        body = (min(x for x, _ in bc), min(y for _, y in bc),
                max(x for x, _ in bc), max(y for _, y in bc))
        placed.append({"id": p["id"], "pins": pins,
                       "cx": p["x"], "cy": p["y"], "body": body})
    return placed


def body_corners(p: dict, cache: dict):
    x0, y0, x1, y1 = schlayout.sym(cache, p)["bbox"]
    rot = p.get("rot", 0)
    pts = [rot_point(x, y, rot) for x, y in
           ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return [(p["x"] + x, p["y"] + y) for x, y in pts]


def esc(s):
    return html.escape(str(s), quote=True)


def render(ir: dict, cache: dict, pin_names: dict) -> str:
    schgen.configure(ir)
    parts = ir["parts"]
    placed = synth_placed(parts, cache)
    builder = (schgen.build_routed_wires if ir.get("auto_route")
               else schgen.build_wires)
    wires, ports, flags, labels = builder(
        parts, placed, ir.get("auto_ports") or [], ir.get("auto_flags") or {})
    by_id = {p["id"]: p for p in placed}
    frames = schgen.fit_frames(ir.get("frames") or [], parts, placed,
                               wires, ports, flags, labels)
    # the MASTER frames (plan `groups`) round the fitted block frames -- the same two-level
    # boxes schgen draws live, so the preview shows what the sheet will show
    gframes = schgen.group_frames(ir.get("groups") or [], frames)

    # sheet extents (schematic +y up -> svg y down: emit with y negated)
    xs, ys = [], []
    for pl in placed:
        for pv in pl["pins"].values():
            xs.append(pv[0])
            ys.append(-pv[1])
    for w in wires:
        line = w["line"]
        xs += line[0::2]
        ys += [-v for v in line[1::2]]
    for f in frames + gframes:
        xs += [f["bbox"][0], f["bbox"][2]]
        ys += [-f["bbox"][1], -f["bbox"][3]]
    pad = 120
    x0, y0 = min(xs) - pad, min(ys) - pad
    w_, h_ = (max(xs) - min(xs)) + 2 * pad, (max(ys) - min(ys)) + 2 * pad

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" '
           f'viewBox="{x0:.0f} {y0:.0f} {w_:.0f} {h_:.0f}" '
           f'font-family="monospace">',
           f'<rect x="{x0:.0f}" y="{y0:.0f}" width="{w_:.0f}" '
           f'height="{h_:.0f}" fill="#fffdf5"/>']

    # master frames under the block frames, block frames under everything else
    for f in gframes:
        fx0, fy0, fx1, fy1 = f["bbox"]
        out.append(f'<rect x="{fx0:.0f}" y="{-fy1:.0f}" '
                   f'width="{fx1-fx0:.0f}" height="{fy1-fy0:.0f}" rx="10" '
                   f'fill="#eef2fa" stroke="#3b4d75" stroke-width="2.2"/>')
        out.append(f'<text x="{fx0+12:.0f}" y="{-fy1+30:.0f}" '
                   f'font-size="{FRAME_FONT * 1.6:.0f}" font-weight="bold" '
                   f'fill="#2f3f63">{esc(f["title"])}</text>')
    for f in frames:
        fx0, fy0, fx1, fy1 = f["bbox"]
        out.append(f'<rect x="{fx0:.0f}" y="{-fy1:.0f}" '
                   f'width="{fx1-fx0:.0f}" height="{fy1-fy0:.0f}" rx="6" '
                   f'fill="#f4f7fd" stroke="#7a8fb8" stroke-width="1.4" '
                   f'stroke-dasharray="8 5"/>')
        out.append(f'<text x="{fx0+10:.0f}" y="{-fy1+22:.0f}" '
                   f'font-size="{FRAME_FONT}" font-weight="bold" '
                   f'fill="#4a5f8a">{esc(f["title"])}</text>')

    # wires under everything else
    for w in wires:
        ln = w["line"]
        pts = " ".join(f"{ln[i]:.0f},{-ln[i+1]:.0f}"
                       for i in range(0, len(ln), 2))
        out.append(f'<polyline points="{pts}" fill="none" '
                   f'stroke="#0a7d29" stroke-width="1.4"/>')

    # net-name captions -- schgen decides WHICH ends get one (only ends the
    # router could not connect); the text grows OUTWARD from the stub end so
    # it never runs back over its own wire (user-caught 2026-08-02)
    for lb in labels:
        cx, cy, _al, crot = schgen.caption_xy(lb)
        dx, dy = lb.get("dx", 1), lb.get("dy", 0)
        if crot:   # vertical stub: text rotated to run along the wire
            anch = "start" if dy > 0 else "end"
            tx = cx + 2.5
            out.append(f'<text x="{tx:.0f}" y="{-cy:.0f}" '
                       f'text-anchor="{anch}" font-size="{NET_FONT}" '
                       f'transform="rotate(-90 {tx:.0f} {-cy:.0f})" '
                       f'fill="#1440c8">{esc(lb["net"])}</text>')
        else:
            anch = "start" if dx > 0 else "end"
            out.append(f'<text x="{cx:.0f}" y="{-cy+2.5:.0f}" '
                       f'text-anchor="{anch}" font-size="{NET_FONT}" '
                       f'fill="#1440c8">{esc(lb["net"])}</text>')

    # part bodies + designators + pins
    part_labels: list[tuple] = []      # (pid, box) -- fed to the overlap lint
    bodies_bb = {}
    for p in parts:
        cs = body_corners(p, cache)
        bodies_bb[p["id"]] = (min(x for x, _ in cs), min(y for _, y in cs),
                              max(x for x, _ in cs), max(y for _, y in cs))
    artwork = schartwork.load_artwork()
    for p in parts:
        corners = body_corners(p, cache)
        # real vendor artwork when the pin-verified entry exists; the body
        # box stays the lint/label geometry either way
        g = schartwork.group(artwork.get(p["lcsc"]), p["x"], p["y"],
                             p.get("rot", 0), p.get("mirror", False))
        tp_pins = list((by_id.get(p["id"]) or {}).get("pins", {}).items())
        if g:
            out.append(g)
        elif len(tp_pins) == 1 and p["id"].upper().startswith("TP"):
            # a test pad is a stem + ring, as on the Live tab (schlive), not a
            # box: the box read as an unknown part (user-caught 2026-11-29)
            import schlive
            (num, c), = tp_pins
            out += schlive._tp_svg([(num, c[0], c[1], None)], corners, "#8a1010")
        else:
            pts = " ".join(f"{x:.0f},{-y:.0f}" for x, y in corners)
            out.append(f'<polygon points="{pts}" fill="#fdf1ec" '
                       f'stroke="#8a1010" stroke-width="1.2"/>')
        # Part label placement (user feedback 2026-08-02: labels must not sit
        # on the wire). NARROW parts (vertical passives, small connectors)
        # get the designator BESIDE the body, clear of the top-pin wire;
        # wide parts keep it centred above the pin cloud. Every label's box
        # is recorded for the overlap lint.
        pl0 = by_id[p["id"]]
        pname = cache[p["lcsc"]].get("name", p["lcsc"])
        lb = schgen.part_label_box(p, pl0)
        if lb and lb[0].startswith("beside"):   # left/right of the body
            bx = lb[1][0]
            cys = (lb[1][1] + lb[1][3]) / 2            # schematic y
            out.append(f'<text x="{bx:.0f}" y="{-cys-1:.0f}" '
                       f'font-size="9" font-weight="bold" '
                       f'text-anchor="start" fill="#111">{esc(p["id"])}</text>')
            out.append(f'<text x="{bx:.0f}" y="{-cys+8:.0f}" font-size="6" '
                       f'text-anchor="start" fill="#666">{esc(pname)}</text>')
        elif lb:                       # above the pin cloud
            cxm = (lb[1][0] + lb[1][2]) / 2
            top = -lb[1][1]                            # screen y of box base
            out.append(f'<text x="{cxm:.0f}" y="{top-13:.0f}" '
                       f'font-size="{DES_FONT}" font-weight="bold" '
                       f'text-anchor="middle" fill="#111">{esc(p["id"])}</text>')
            out.append(f'<text x="{cxm:.0f}" y="{top-3:.0f}" font-size="7" '
                       f'text-anchor="middle" fill="#666">{esc(pname)}</text>')
        if lb:
            part_labels.append((p["id"], lb[1]))
        names = pin_names.get(p["lcsc"], {})
        pl = by_id[p["id"]]
        for num, pv in pl["pins"].items():
            px, py = pv[0], pv[1]
            label = names.get(num, num)
            if len(pv) > 2 and pv[2] in _PDIR:
                sdx, sdy = _PDIR[pv[2]]
                # pin LEG: run from the pin dot all the way back to the body
                # edge, not a fixed 10 units -- symbols whose real pin length
                # is longer left the dot visibly detached from its block
                # (user-caught 2026-08-02: "pins floating away from the
                # block"). The live symbol always draws a connected leg.
                bb = bodies_bb[p["id"]]
                # the pin sits OUTSIDE the body in its exit direction, so the
                # body edge it returns to is the one on that same side
                edge = ((bb[2] if sdx > 0 else bb[0]) if sdx
                        else (bb[3] if sdy > 0 else bb[1]))
                ix = edge if sdx else px
                iy = edge if sdy else py
                if (px - ix) * sdx + (py - iy) * sdy <= 0:   # dot inside body
                    ix, iy = px - sdx * 10, py - sdy * 10
                out.append(f'<line x1="{px:.0f}" y1="{-py:.0f}" '
                           f'x2="{ix:.0f}" y2="{-iy:.0f}" '
                           f'stroke="#8a1010" stroke-width="1.1"/>')
                # pin NAME just INSIDE the body edge (never straddling the
                # outline): anchored at the leg's inner end + 3 units
                tx, ty = ix - sdx * 3, iy - sdy * 3
                if sdx:
                    anch = "start" if sdx < 0 else "end"
                    out.append(
                        f'<text x="{tx:.0f}" y="{-ty+2:.0f}" '
                        f'font-size="{PIN_FONT}" text-anchor="{anch}" '
                        f'fill="#555">{esc(label)}</text>')
                elif (bb[3] - bb[1]) >= PIN_FONT * len(label) * 0.62 + 6:
                    # rotated name only when the body is tall enough to hold
                    # it; on a narrow 2/3-pin connector it would sit on the
                    # outline, which is what looked like text-over-block
                    anch = "start" if sdy < 0 else "end"
                    out.append(
                        f'<text x="{tx:.0f}" y="{-ty:.0f}" '
                        f'font-size="{PIN_FONT}" text-anchor="{anch}" '
                        f'transform="rotate(-90 {tx:.0f} {-ty:.0f})" '
                        f'fill="#555">{esc(label)}</text>')
            else:
                dx = 3 if px >= pl["cx"] else -3
                anch = "start" if px >= pl["cx"] else "end"
                out.append(f'<text x="{px+dx:.0f}" y="{-py-2:.0f}" '
                           f'font-size="{PIN_FONT}" text-anchor="{anch}" '
                           f'fill="#555">{esc(label)}</text>')
            out.append(f'<circle cx="{px:.0f}" cy="{-py:.0f}" r="1.6" '
                       f'fill="#8a1010"/>')

    # ports: pentagon glyph extending along its measured direction
    _DIR = {0: (-1, 0), 180: (1, 0), 90: (0, 1), 270: (0, -1)}
    for p in ports:
        dx, dy = _DIR[p.get("rot", 0) % 360]
        x1, y1 = p["x"], p["y"]
        # pentagon: anchor tip -> 30-long body
        if dx:
            bx = x1 + dx * 30
            pts = [(x1, y1), (x1 + dx * 8, y1 + 5), (bx, y1 + 5),
                   (bx, y1 - 5), (x1 + dx * 8, y1 - 5)]
            tx, anch = bx + dx * 3, ("start" if dx > 0 else "end")
            xform = ""
            ty = -(y1 + 3)
        else:
            # vertical port: text ROTATED along the glyph axis, matching the
            # live createNetPort render -- horizontal text on adjacent
            # vertical ports piled into a jumble (user-caught 2026-08-02)
            by_ = y1 + dy * 30
            pts = [(x1, y1), (x1 + 5, y1 + dy * 8), (x1 + 5, by_),
                   (x1 - 5, by_), (x1 - 5, y1 + dy * 8)]
            tx, anch = x1 + 2.5, ("start" if dy > 0 else "end")
            ty = -(by_ + dy * 3)
            xform = f' transform="rotate(-90 {tx:.0f} {ty:.0f})"'
        s = " ".join(f"{x:.0f},{-y:.0f}" for x, y in pts)
        out.append(f'<polygon points="{s}" fill="#fff" stroke="#7a2fbf" '
                   f'stroke-width="1"/>')
        out.append(f'<text x="{tx:.0f}" y="{ty:.0f}" font-size="{NET_FONT}" '
                   f'text-anchor="{anch}"{xform} fill="#7a2fbf">'
                   f'{esc(p["net"])}</text>')

    # flags: Ground = 3 shrinking bars, Power = bar; oriented by measured rot
    _FDIR = {"Ground": {0: (0, -1), 180: (0, 1), 90: (-1, 0), 270: (1, 0)},
             "Power": {0: (0, 1), 180: (0, -1), 90: (-1, 0), 270: (1, 0)}}
    for f in flags:
        dx, dy = _FDIR[f["kind"]][f.get("rot", 0) % 360]
        x1, y1 = f["x"], f["y"]
        x2, y2 = x1 + dx * 10, y1 + dy * 10
        col = "#333" if f["kind"] == "Ground" else "#b02020"
        out.append(f'<line x1="{x1:.0f}" y1="{-y1:.0f}" x2="{x2:.0f}" '
                   f'y2="{-y2:.0f}" stroke="{col}" stroke-width="1.2"/>')
        px_, py_ = (-dy, dx)  # perpendicular
        if f["kind"] == "Ground":
            for i, half in enumerate((9, 6, 3)):
                ox, oy = x2 + dx * i * 3, y2 + dy * i * 3
                out.append(
                    f'<line x1="{ox - px_*half:.0f}" y1="{-(oy - py_*half):.0f}" '
                    f'x2="{ox + px_*half:.0f}" y2="{-(oy + py_*half):.0f}" '
                    f'stroke="{col}" stroke-width="1.4"/>')
        else:
            out.append(
                f'<line x1="{x2 - px_*8:.0f}" y1="{-(y2 - py_*8):.0f}" '
                f'x2="{x2 + px_*8:.0f}" y2="{-(y2 + py_*8):.0f}" '
                f'stroke="{col}" stroke-width="2"/>')
            out.append(f'<text x="{x2 + dx*4:.0f}" y="{-(y2 + dy*12):.0f}" '
                       f'font-size="{NET_FONT}" text-anchor="middle" '
                       f'fill="{col}">{esc(f["net"])}</text>')

    # ---- overlap lint: marker/label boxes vs foreign part bodies ----
    # Catches the class of defect the user spotted by eye on 2026-08-02
    # (ports piling onto the connector, flags inside neighbour parts).
    def aabb(pts):
        return (min(x for x, _ in pts), min(y for _, y in pts),
                max(x for x, _ in pts), max(y for _, y in pts))

    def hit(a, b):
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    bodies = {p["id"]: aabb(body_corners(p, cache)) for p in parts}
    # marker_box is schgen's own reservation maths, so a clash here means the
    # lane allocator genuinely ran out of room -- not that lint and layout
    # measured the same glyph differently.
    boxes = [("port", p["net"], schgen.marker_box(p, "port")) for p in ports]
    boxes += [("flag", f["net"], schgen.marker_box(f, "flag")) for f in flags]
    boxes += [("caption", lb["net"], schgen.marker_box(lb, "text"))
              for lb in labels]

    clashes = []
    for kind, net, box in boxes:
        for pid, bb in bodies.items():
            if hit(box, bb):
                clashes.append((f"{kind} {net} overlaps {pid}", box))
        for pid, lbox in part_labels:
            if hit(box, lbox):
                clashes.append((f"{kind} {net} overlaps {pid} label", box))
        for f in frames:
            fb = f["bbox"]
            if not (fb[0] <= box[0] and box[2] <= fb[2]
                    and fb[1] <= box[1] and box[3] <= fb[3]) \
                    and hit(box, (fb[0], fb[1], fb[2], fb[3])):
                clashes.append((f"{kind} {net} straddles frame "
                                f"{f['name']}", box))
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if boxes[i][1] != boxes[j][1] and hit(boxes[i][2], boxes[j][2]):
                clashes.append((f"{boxes[i][0]} {boxes[i][1]} overlaps "
                                f"{boxes[j][0]} {boxes[j][1]}", boxes[i][2]))
    for i in range(len(part_labels)):
        for j in range(i + 1, len(part_labels)):
            if hit(part_labels[i][1], part_labels[j][1]):
                clashes.append((f"label {part_labels[i][0]} overlaps label "
                                f"{part_labels[j][0]}", part_labels[i][1]))
    # ---- WIRE MERGE lint: touching wires of different nets = a real short
    # (EasyEDA merges touching wires regardless of labels -- verified live).
    for msg, mx, my in schgen.wire_merge_lint(wires):
        clashes.append((f"WIRE MERGE: {msg}", (mx - 9, my - 9, mx + 9, my + 9)))
    # markers sitting on a foreign wire read as connected even when they are
    # not -- the ground-glyph-on-the-chain-wire defect (user crop 2026-08-02)
    wire_segs = [(w["net"], s) for w in wires
                 for s in schgen._segs_of(w["line"])]
    for kind, net, box in boxes:
        for wnet, s in wire_segs:
            if wnet != net and hit(box, schgen._fat_seg(s, 0.5)):
                clashes.append((f"{kind} {net} covers {wnet} wire", box))
                break
    # a DESIGNATOR sitting on a wire is the same defect class as a glyph on a
    # wire -- it reads as belonging to that net (user-caught on J4 2026-08-02)
    for pid, lbox in part_labels:
        for wnet, s in wire_segs:
            if hit(lbox, schgen._fat_seg(s, 0.5)):
                clashes.append((f"label {pid} covers {wnet} wire", lbox))
                break
    for msg, box in clashes:
        out.append(f'<rect x="{box[0]:.0f}" y="{-box[3]:.0f}" '
                   f'width="{box[2]-box[0]:.0f}" height="{box[3]-box[1]:.0f}" '
                   f'fill="none" stroke="#e00" stroke-width="2" '
                   f'stroke-dasharray="4 3"><title>{esc(msg)}</title></rect>')
    if clashes:
        # This lints the PREDICTED redraw, not the sheet. Wires and markers
        # here are the solver's, and only ~76%/94% of them coincide with what
        # EasyEDA actually has; frames may be absorbed (real). A clash means
        # "regenerating would draw this", never "your board has this" --
        # reading it the second way cost a review cycle (2026-08-04).
        print(f"OVERLAP LINT ({len(clashes)}) — of the PREDICTED redraw, not "
              f"the live sheet; red dashed boxes in the SVG.")
        print("  Check the Live tab before acting: schcheck/schlint are the "
              "verdict on what is actually drawn.")
        for msg, _ in clashes[:20]:
            print("  -", msg)
    else:
        print("overlap lint: clean (predicted redraw)")

    out.append("</svg>")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ir")
    ap.add_argument("-o", "--out", default="")
    ap.add_argument("--pinmap", default="")
    a = ap.parse_args()
    ir_path = pathlib.Path(a.ir)
    ir = json.loads(ir_path.read_text())
    cache = load_cache()
    pm_path = pathlib.Path(a.pinmap) if a.pinmap \
        else ir_path.parent / "pinmap.json"
    pin_names = {}
    if pm_path.is_file():
        raw = json.loads(pm_path.read_text())
        pin_names = {cid: {p[0]: p[1] for p in v.get("pins", [])}
                     for cid, v in raw.items() if isinstance(v, dict)}
    out = pathlib.Path(a.out) if a.out \
        else ir_path.parent / "layout-preview.svg"
    pages = ir.get("pages")
    if pages:
        # per-page renders (pages restart at the origin, so one combined
        # canvas would stack them on top of each other); the plain -o path
        # gets page 1 so the panel's /plan view keeps working.
        for i, pg in enumerate(pages):
            sub = dict(ir)
            sub["parts"] = [p for p in ir["parts"]
                            if (p.get("page") or pages[0]["key"]) == pg["key"]]
            sub["frames"] = [f for f in ir.get("frames") or []
                             if f.get("page") == pg["key"]]
            svg = render(sub, cache, pin_names)
            dest = out if i == 0 else out.with_name(
                f"{out.stem}-{pg['key']}{out.suffix}")
            dest.write_text(svg, encoding="utf-8")
            print(f"wrote {dest}  [{pg['title']}]")
        return
    svg = render(ir, cache, pin_names)
    out.write_text(svg, encoding="utf-8")
    print("wrote", out)


if __name__ == "__main__":
    main()
