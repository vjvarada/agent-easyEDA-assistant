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
    """Line ids on BOARD_OUTLINE (the pre-2026-09-18 form)."""
    return exj(f"""
const ls = await eda.pcb_PrimitiveLine.getAllPrimitiveId(undefined, {OUTLINE_LAYER});
return ls || [];""") or []


def read_outline_polylines():
    """[{id, points:[[x,y]...] mil}] for every polyline on BOARD_OUTLINE --
    the form the app's own Auto Routing dialog demands: on 2026-09-18 it
    refused a board whose outline was the closed 36-line chain this script
    used to draw ("Please draw a board outline first!") and routed the moment
    the same ring existed as ONE pcb_PrimitivePolyline. Everything this
    script draws is a polyline now; --convert turns an old line ring into one."""
    raw = exj(f"""
const ps = await eda.pcb_PrimitivePolyline.getAll().catch(() => []);
const out = [];
for (const p of (ps || [])) {{
  if (p.layer !== {OUTLINE_LAYER}) continue;
  let src = null;
  try {{ src = (p.polygon && p.polygon.polygon) || null; }} catch (e) {{}}
  out.push({{id: p.primitiveId, src: src || []}});
}}
return out;""", timeout=60) or []
    out = []
    for p in raw:
        pts, i = [], 0
        src = p["src"]
        while i < len(src):
            if isinstance(src[i], str):
                i += 1
                continue
            if i + 1 < len(src) and not isinstance(src[i + 1], str):
                pts.append([src[i], src[i + 1]])
                i += 2
            else:
                i += 1
        out.append({"id": p["id"], "points": pts})
    return out


def chain_lines(segs, tol=0.02):
    """Unordered [x1,y1,x2,y2] segments -> one closed ring of points, or None."""
    left = [tuple(s) for s in segs]
    if not left:
        return None
    x1, y1, x2, y2 = left.pop(0)
    pts = [(x1, y1), (x2, y2)]
    while left:
        tail = pts[-1]
        hit = None
        for i, (a, b, c, d) in enumerate(left):
            if abs(a - tail[0]) < tol and abs(b - tail[1]) < tol:
                hit, nxt = i, (c, d)
                break
            if abs(c - tail[0]) < tol and abs(d - tail[1]) < tol:
                hit, nxt = i, (a, b)
                break
        if hit is None:
            return None
        left.pop(hit)
        pts.append(nxt)
    if abs(pts[0][0] - pts[-1][0]) < tol and abs(pts[0][1] - pts[-1][1]) < tol:
        pts.pop()
        return pts
    return None


def create_polyline(ring_mil, width_mil):
    """One closed, LOCKED polyline on BOARD_OUTLINE from a ring of mil points;
    returns its primitiveId after a read-back, or None."""
    src = [ring_mil[0][0], ring_mil[0][1], "L"]
    for x, y in ring_mil[1:]:
        src += [x, y]
    src += [ring_mil[0][0], ring_mil[0][1]]
    return exj(f"""
const cp = eda.pcb_MathPolygon.createComplexPolygon({json.dumps(src)});
const polys = cp.toPolygon();
const pl = await eda.pcb_PrimitivePolyline.create('', {OUTLINE_LAYER}, polys[0], {width_mil:.2f}, true);
await new Promise(r => setTimeout(r, 400));
const back = (await eda.pcb_PrimitivePolyline.getAll()).filter(p => p.layer === {OUTLINE_LAYER});
const id = pl && pl.primitiveId;
return back.some(p => p.primitiveId === id) ? id : null;""", timeout=90)


def delete_lines(ids):
    """Delete outline lines, unlocking first (they are drawn locked)."""
    if not ids:
        return True
    return exj(f"""
const ids = {json.dumps(ids)};
for (const id of ids) {{ try {{ await eda.pcb_PrimitiveLine.modify(id, {{primitiveLock: false}}); }} catch (e) {{}} }}
return await eda.pcb_PrimitiveLine.delete(ids);""", timeout=120)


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
                   help="delete every BOARD_OUTLINE polyline and line (and MH pads)")
    p.add_argument("--convert", action="store_true",
                   help="turn an existing LINE ring into the one closed polyline the "
                        "router accepts, then delete the lines")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()

    preflight()
    require_pcb()

    if args.status:
        ids = read_outline()
        pls = read_outline_polylines()
        print(f"{len(pls)} outline polyline(s) "
              f"({', '.join(str(len(q['points'])) + ' pts' for q in pls) or '-'}) and "
              f"{len(ids)} outline line(s) on BOARD_OUTLINE")
        if ids and not pls:
            print("  lines only: the Auto Routing dialog will refuse this board -- run --convert --apply")
        if ids and pls:
            print("  BOTH forms present (doubled ring) -- run --convert --apply to drop the lines")
        return

    if args.convert:
        ids = read_outline()
        pls = read_outline_polylines()
        segs = exj(f"""
const ls = await eda.pcb_PrimitiveLine.getAll(undefined, {OUTLINE_LAYER});
return (ls || []).map(l => [l.startX, l.startY, l.endX, l.endY]);""", timeout=60) or []
        ring = chain_lines(segs) if segs else None
        if not ids and pls:
            print(f"already a polyline outline ({len(pls)}), no lines to convert")
            return
        if ids and ring is None:
            sys.exit(f"{len(ids)} outline line(s) do not chain into one closed ring -- fix by hand first")
        print(f"{len(ids)} line(s) chain into a {len(ring)}-point ring"
              + (f"; {len(pls)} polyline(s) already present" if pls else ""))
        if not args.apply:
            print("dry run -- add --apply to " + ("delete the lines" if pls else "create the polyline and delete the lines"))
            return
        if not pls:
            pid = create_polyline(ring, LINE_W_MM * MIL)
            if not pid:
                sys.exit("polyline create did not read back -- nothing deleted")
            print(f"polyline {pid} created and read back ({len(ring)} points, locked)")
        ok = delete_lines(ids)
        left = read_outline()
        print(f"deleted lines: {ok}; {len(left)} line(s) remain, "
              f"{len(read_outline_polylines())} polyline(s) on BOARD_OUTLINE")
        sys.exit(0 if not left else 1)

    if args.clear:
        ids = read_outline()
        pl_ids = [q["id"] for q in read_outline_polylines()]
        mh = exj("""
const ids = await eda.pcb_PrimitivePad.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const p = await eda.pcb_PrimitivePad.get(id);
  if (p && p.padNumber === 'MH') out.push(id);
}
return out;""", timeout=120) or []
        if not ids and not pl_ids and not mh:
            print("no outline polylines, lines or MH pads to delete")
            return
        if not args.apply:
            print(f"would delete {len(pl_ids)} outline polyline(s), {len(ids)} outline "
                  f"line(s) and {len(mh)} mounting hole(s) -- add --apply")
            return
        ok0 = exj(f"""const ids={json.dumps(pl_ids)};
for (const id of ids) {{ try {{ await eda.pcb_PrimitivePolyline.modify(id, {{primitiveLock: false}}); }} catch (e) {{}} }}
return await eda.pcb_PrimitivePolyline.delete(ids);""", timeout=120) if pl_ids else True
        ok = delete_lines(ids) if ids else True
        ok2 = exj(f"return await eda.pcb_PrimitivePad.delete({json.dumps(mh)});") if mh else True
        hf = Path(__file__).resolve().parent.parent.parent / ".tmp" / "board-holes.json"
        if hf.exists():
            hf.unlink()
        left = read_outline()
        leftp = read_outline_polylines()
        print(f"deleted polylines: {ok0}, lines: {ok}, holes: {ok2}; "
              f"{len(leftp)} polyline(s) + {len(left)} line(s) remain")
        sys.exit(0 if not (left or leftp) else 1)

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
    existing_p = read_outline_polylines()
    if existing or existing_p:
        sys.exit(f"an outline already exists ({len(existing_p)} polyline(s), "
                 f"{len(existing)} lines) -- run --clear --apply first, or edit it in EasyEDA")

    lw = LINE_W_MM * MIL
    # ONE closed polyline (the router's outline form), not a chain of lines
    ring = chain_lines([(a * MIL, b * MIL, c * MIL, d * MIL)
                        for a, b, c, d in lines if (a, b) != (c, d)])
    if ring is None:
        sys.exit("internal: the generated edges do not chain into a ring")
    js_holes = []
    for hx, hy, hd in holes:
        px, py, pd = (x0 + hx) * MIL, (y0 + hy) * MIL, hd * MIL
        # NOT `ring`: that name holds the outline's point list, and reusing it here handed
        # create_polyline a float -- every run WITH holes crashed (2026-11-28, stratos2-compute)
        annulus = pd * (1.6 if args.plated else 1.0)
        net = json.dumps(args.net if args.plated else "")
        js_holes.append(
            f"await eda.pcb_PrimitivePad.create({MULTI_LAYER}, 'MH', "
            f"{px:.2f}, {py:.2f}, 0, ['ELLIPSE', {annulus:.2f}, {annulus:.2f}, 0], "
            f"{net}, ['ROUND', {pd:.2f}], 0, 0, 0, "
            f"{'true' if args.plated else 'false'}, 0, undefined, null, "
            f"null, true);")

    pid = create_polyline(ring, lw)
    if not pid:
        sys.exit("VERIFY FAILED: the outline polyline did not read back")
    # One hole per call, each read back by its primitiveId. The batched form (all creates in one
    # /execute, then `return true`) came back EMPTY on 2026-11-28 and created none of the four,
    # while the identical create run singly succeeded every time.
    for js in js_holes:
        call = js.replace("await eda.pcb_PrimitivePad.create(", "const p = await eda.pcb_PrimitivePad.create(", 1)
        pid_h = exj(f"try {{ {call} return JSON.stringify(p ? p.primitiveId : null); }} "
                    f"catch (e) {{ return JSON.stringify('ERR ' + String(e && (e.message || e))); }}", timeout=60)
        if not pid_h or str(pid_h).startswith("ERR"):
            sys.exit(f"VERIFY FAILED: mounting hole not created ({pid_h})")

    got = read_outline_polylines()
    if not got or len(got[0]["points"]) < len(ring) - 1:
        sys.exit(f"VERIFY FAILED: outline polyline read back with "
                 f"{len(got[0]['points']) if got else 0} points, wanted {len(ring)}")

    # Record the holes for pcbfloor's keep-outs: a mounting hole is a bare
    # PAD, not a component, so nothing that reads components ever sees it.
    # This file is the link; it goes stale if holes are dragged in-app.
    if holes:
        tmp = Path(__file__).resolve().parent.parent.parent / ".tmp"
        tmp.mkdir(exist_ok=True)
        (tmp / "board-holes.json").write_text(json.dumps(
            {"holes_mm": [[round(x0 + hx, 3), round(y0 + hy, 3), hd]
                          for hx, hy, hd in holes]}), encoding="utf-8")
    print(f"drawn and verified: one outline polyline, {len(ring)} points ({pid})"
          + (f" + {len(js_holes)} holes" if js_holes else "")
          + " (all locked). Refresh: curl -s -X POST localhost:3737/api/refresh")


if __name__ == "__main__":
    main()
