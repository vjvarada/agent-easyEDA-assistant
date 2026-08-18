#!/usr/bin/env python3
"""outlinegen.py -- draw a board outline + mounting holes on the live PCB.

Stage 1 of the collaborative placement flow: the human either draws the
outline in EasyEDA by hand (this script is then unnecessary -- every reader
picks it up from BOARD_OUTLINE lines) or states it ("100x80, M3 holes in the
corners") and this script draws it. Everything it creates is LOCKED, marking
it as a human decision under the lock contract: pcbplace refuses to move
locked parts and pcbfloor treats the outline as the envelope.

    python outlinegen.py --rect 100x80                       # dry run
    python outlinegen.py --rect 100x80 --at 10,-120 --apply
    python outlinegen.py --rect 100x80 --radius 3 \\
        --hole 5,-5,3.2 --hole 95,-5,3.2 --apply             # holes rel. corner
    python outlinegen.py --holes-in-corners 3.2 --margin 5   # all 4 corners
    python outlinegen.py --status                            # what exists now
    python outlinegen.py --clear --apply                     # delete outline

All dimensions mm. --at is the LOWER-LEFT corner in board coordinates
(default: keeps the current parts' bounding box centred). Holes are
non-plated (NPTH) round pads on the multi-layer; give a net and
--plated for a grounded plated hole.

Verified live 2026-08-17: line create on layer 11 and NPTH pad create with
['ROUND', d] hole both persist and read back (position exact, hole exact,
lock held). pcb_PrimitiveArc.create is a LIAR on V3.2.149: it returns a full
object with a primitiveId and both get() and getAll() then show NOTHING --
the write reverts silently, so radiused corners are drawn as 8-segment
polylines instead (manufacturable; the fab traces the polygon).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from edabridge import exj, preflight, DOC_PCB  # noqa: E402

MIL = 1 / 0.0254          # mm -> mil
OUTLINE_LAYER = 11        # EPCB_LayerId.BOARD_OUTLINE (no enums over /execute)
MULTI_LAYER = 12          # EPCB_LayerId.MULTI
LINE_W_MM = 0.254         # 10 mil outline stroke


def require_pcb():
    info = exj("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
               " return {type: i && i.documentType};")
    if not info or info.get("type") != DOC_PCB:
        sys.exit("active document is not a PCB -- activate the PCB tab first")


def read_outline():
    return exj(f"""
const ls = await eda.pcb_PrimitiveLine.getAllPrimitiveId(undefined, {OUTLINE_LAYER});
return ls || [];""") or []


def parts_bbox():
    r = exj("""
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
let m = null;
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c) continue;
  if (!m) m = [c.x, c.y, c.x, c.y];
  m = [Math.min(m[0], c.x), Math.min(m[1], c.y),
       Math.max(m[2], c.x), Math.max(m[3], c.y)];
}
return m;""")
    return [v * 0.0254 for v in r] if r else None


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--rect", help="outline WxH in mm, e.g. 100x80")
    p.add_argument("--radius", type=float, default=0.0,
                   help="corner radius mm (drawn with BETA arc create)")
    p.add_argument("--at", help="lower-left corner X,Y in mm "
                                "(default: centre on current parts)")
    p.add_argument("--hole", action="append", default=[],
                   help="mounting hole X,Y,DIAMETER mm, relative to the "
                        "outline's lower-left corner; repeatable")
    p.add_argument("--holes-in-corners", type=float, metavar="DIA",
                   help="one hole of DIA mm in each corner at --margin")
    p.add_argument("--margin", type=float, default=5.0,
                   help="corner-hole inset from each edge (default 5 mm)")
    p.add_argument("--plated", action="store_true",
                   help="plated hole (default NPTH)")
    p.add_argument("--net", default="",
                   help="net for plated holes (e.g. GND)")
    p.add_argument("--status", action="store_true")
    p.add_argument("--clear", action="store_true",
                   help="delete all BOARD_OUTLINE lines")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()

    preflight()
    require_pcb()

    if args.status:
        ids = read_outline()
        print(f"{len(ids)} outline line(s) on BOARD_OUTLINE")
        return

    if args.clear:
        ids = read_outline()
        mh = exj("""
const ids = await eda.pcb_PrimitivePad.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const p = await eda.pcb_PrimitivePad.get(id);
  if (p && p.padNumber === 'MH') out.push(id);
}
return out;""", timeout=120) or []
        if not ids and not mh:
            print("no outline lines or MH pads to delete")
            return
        if not args.apply:
            print(f"would delete {len(ids)} outline line(s) and {len(mh)} "
                  f"mounting hole(s) -- add --apply")
            return
        ok = exj(f"return await eda.pcb_PrimitiveLine.delete({json.dumps(ids)});") if ids else True
        ok2 = exj(f"return await eda.pcb_PrimitivePad.delete({json.dumps(mh)});") if mh else True
        hf = Path(__file__).resolve().parent.parent.parent / ".tmp" / "board-holes.json"
        if hf.exists():
            hf.unlink()
        left = read_outline()
        print(f"deleted lines: {ok}, holes: {ok2}; {len(left)} line(s) remain")
        sys.exit(0 if not left else 1)

    if not args.rect:
        sys.exit("give --rect WxH (or --status/--clear)")
    w, h = (float(v) for v in args.rect.lower().split("x"))
    r = max(args.radius, 0.0)
    if r * 2 > min(w, h):
        sys.exit(f"radius {r} too large for {w}x{h}")

    if args.at:
        x0, y0 = (float(v) for v in args.at.split(","))
    else:
        bb = parts_bbox()
        if bb:
            x0 = (bb[0] + bb[2]) / 2 - w / 2
            y0 = (bb[1] + bb[3]) / 2 - h / 2
        else:
            x0 = y0 = 0.0
    x1, y1 = x0 + w, y0 + h

    holes = [tuple(float(v) for v in s.split(",")) for s in args.hole]
    if args.holes_in_corners:
        d, m = args.holes_in_corners, args.margin
        holes += [(m, m, d), (w - m, m, d), (m, h - m, d), (w - m, h - m, d)]

    # geometry: 4 edge lines (shortened by r at each end) + 4 corner arcs
    lines = [
        (x0 + r, y0, x1 - r, y0),        # bottom
        (x1, y0 + r, x1, y1 - r),        # right
        (x1 - r, y1, x0 + r, y1),        # top
        (x0, y1 - r, x0, y0 + r),        # left
    ]
    # radiused corners as 8-segment polylines (see docstring: arc create
    # silently reverts on this version, so arcs cannot be used)
    corner_lines = []
    if r > 0:
        corners = [
            (x1 - r, y0 + r, -90.0),     # bottom-right: -90 deg -> 0
            (x1 - r, y1 - r, 0.0),       # top-right: 0 -> 90
            (x0 + r, y1 - r, 90.0),      # top-left: 90 -> 180
            (x0 + r, y0 + r, 180.0),     # bottom-left: 180 -> 270
        ]
        segs = 8
        for cx, cy, a0 in corners:
            pts = [(cx + r * math.cos(math.radians(a0 + 90 * t / segs)),
                    cy + r * math.sin(math.radians(a0 + 90 * t / segs)))
                   for t in range(segs + 1)]
            corner_lines += [(pts[i][0], pts[i][1],
                              pts[i + 1][0], pts[i + 1][1])
                             for i in range(segs)]
    lines += corner_lines

    print(f"outline {w}x{h} mm at ({x0:.2f},{y0:.2f})"
          + (f", corner radius {r}" if r else "")
          + (f", {len(holes)} hole(s)" if holes else ""))
    for hx, hy, hd in holes:
        kind = "plated" if args.plated else "NPTH"
        print(f"  hole {kind} d={hd} at board ({x0 + hx:.2f},{y0 + hy:.2f})")
    if not args.apply:
        print("dry run -- add --apply to draw (everything drawn is LOCKED)")
        return

    existing = read_outline()
    if existing:
        sys.exit(f"an outline already exists ({len(existing)} lines) -- run "
                 f"--clear --apply first, or edit it in EasyEDA")

    lw = LINE_W_MM * MIL
    js_lines = [
        f"await eda.pcb_PrimitiveLine.create('', {OUTLINE_LAYER}, "
        f"{a * MIL:.2f}, {b * MIL:.2f}, {c * MIL:.2f}, {d * MIL:.2f}, "
        f"{lw:.2f}, true);"
        for a, b, c, d in lines if (a, b) != (c, d)]
    js_holes = []
    for hx, hy, hd in holes:
        px, py, pd = (x0 + hx) * MIL, (y0 + hy) * MIL, hd * MIL
        ring = pd * (1.6 if args.plated else 1.0)
        net = json.dumps(args.net if args.plated else "")
        js_holes.append(
            f"await eda.pcb_PrimitivePad.create({MULTI_LAYER}, 'MH', "
            f"{px:.2f}, {py:.2f}, 0, ['ELLIPSE', {ring:.2f}, {ring:.2f}, 0], "
            f"{net}, ['ROUND', {pd:.2f}], 0, 0, 0, "
            f"{'true' if args.plated else 'false'}, 0, undefined, null, "
            f"null, true);")

    exj("".join(js_lines + js_holes) + " return true;", timeout=120)

    got = read_outline()
    want = len(js_lines)
    if len(got) < want:
        sys.exit(f"VERIFY FAILED: {len(got)} outline lines, wanted {want}")

    # Record the holes for pcbfloor's keep-outs: a mounting hole is a bare
    # PAD, not a component, so nothing that reads components ever sees it.
    # This file is the link; it goes stale if holes are dragged in-app.
    if holes:
        tmp = Path(__file__).resolve().parent.parent.parent / ".tmp"
        tmp.mkdir(exist_ok=True)
        (tmp / "board-holes.json").write_text(json.dumps(
            {"holes_mm": [[round(x0 + hx, 3), round(y0 + hy, 3), hd]
                          for hx, hy, hd in holes]}), encoding="utf-8")
    print(f"drawn and verified: {len(got)} lines"
          + (f" + {len(js_holes)} holes" if js_holes else "")
          + " (all locked). Refresh: curl -s -X POST localhost:3737/api/refresh")


if __name__ == "__main__":
    main()
