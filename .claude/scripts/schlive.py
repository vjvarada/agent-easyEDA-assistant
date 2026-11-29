#!/usr/bin/env python3
"""schlive.py -- render the LIVE sheet (not the plan) to SVG, edits marked.

`layout-preview.svg` answers "what will the solver draw?". This answers "what
is actually on the user's screen right now, and what did they change?" -- the
local mirror. It renders `live.json` (schsync pull output) verbatim: real
part positions, real wire segments, real marker glyphs, nothing recomputed.

Anything that differs from `baseline.json` is ringed in amber with the change
text as an SVG <title>, so hovering a part in the panel says
"VALUE R_T1 '' -> '120R'" instead of leaving the user to spot it.

    python .claude/scripts/schlive.py boards/<b>/live.json [-o out.svg]

Nothing here touches the bridge -- schwatch.py calls render_live() directly
after a pull, and this CLI is for re-rendering an existing snapshot.
"""
from __future__ import annotations

import argparse
import html
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import schartwork                                         # noqa: E402
from schlayout import load_cache, rot_point               # noqa: E402
from schsync import ROT_READ, console_utf8                # noqa: E402

PIN_FONT = 6
NET_FONT = 7
DES_FONT = 10
# Marker glyphs are components, so their reported rotation is mirrored the
# same way a part's is (see schsync.ROT_READ). Directions below are in
# create-space, matching schpreview's port/flag tables.
_PORT_DIR = {0: (-1, 0), 180: (1, 0), 90: (0, 1), 270: (0, -1)}
_FLAG_DIR = {"Ground": {0: (0, -1), 180: (0, 1), 90: (-1, 0), 270: (1, 0)},
             "Power": {0: (0, 1), 180: (0, -1), 90: (-1, 0), 270: (1, 0)}}
FALLBACK_BBOX = (-20.0, -12.0, 20.0, 12.0)     # part we have never measured
_LEG_DIR = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def esc(s) -> str:
    return html.escape(str(s), quote=True)


def _kind(marker: str) -> str:
    """'Ground-GND' -> 'Ground', 'Netport-IN' -> 'Netport'."""
    return (marker or "").split("-", 1)[0] or "Netport"


def cache_entry(p: dict, cache: dict):
    """The symbol-metrics entry for one LIVE part, or None.

    A library-only device (no LCSC code -- the comms-v2 test pad is
    `SYS:385eb...@0819f...`) is cached under its device key, but the live
    sheet reports its SUBPART ('Test-Point.1') in the lcsc field, so a plain
    lookup missed every test point on the compute sheet and drew it as a
    "not in symbol cache" box (user-caught 2026-11-29). Fall back to the
    symbol NAME, and only when exactly one cached device carries it."""
    entry = cache.get(p.get("lcsc") or "")
    if entry:
        return entry
    name = p.get("name") or (p.get("subPart") or "").rsplit(".", 1)[0]
    if not name:
        return None
    hits = [e for k, e in cache.items()
            if not k.startswith("C") and e.get("name") == name]
    return hits[0] if len(hits) == 1 else None


def part_geom(p: dict, cache: dict):
    """Body corners + absolute pin coords (with exit dir) for one live part."""
    entry = cache_entry(p, cache)
    bbox = tuple(entry["bbox"]) if entry else FALLBACK_BBOX
    rot = int(p.get("rot") or 0)
    x0, y0, x1, y1 = bbox
    corners = [rot_point(x, y, rot) for x, y in
               ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    corners = [(p["x"] + dx, p["y"] + dy) for dx, dy in corners]
    pins = []
    if entry:
        dirs = entry.get("pindirs") or {}
        for num, pv in entry["pins"].items():
            rx, ry = rot_point(pv[0], pv[1], rot)
            pd = dirs.get(num)
            exit_dir = None if pd is None else (pd - rot) % 360
            pins.append((num, p["x"] + rx, p["y"] + ry, exit_dir))
    return corners, pins, entry is not None


# EasyEDA's own symbol graphics are NOT reachable offline: the sheet source
# references a symbol only by partId, lib_Symbol.get / getRenderImage and
# sys_FileManager.getSymbolFileBySymbolUuid all throw (permission-gated), the
# project DB's component table is empty, and in half-offline mode the LCSC
# library lives server-side. So 2-pin passives are drawn as their CONVENTIONAL
# schematic glyph, classified by designator prefix -- which is reliable here
# because schgen forces designator == plan part id. ICs and connectors stay
# rectangles, which is what EasyEDA draws for them anyway.
def _glyph_kind(des: str, npins: int) -> str:
    if npins == 1 and (des or "").upper().startswith("TP"):
        return "tp"
    if npins != 2:
        return "box"
    d = (des or "").upper()
    if d.startswith("R"):
        return "res"
    if d.startswith("C"):
        return "cap"
    if d.startswith(("FB", "L")):
        return "ind"
    if d.startswith("LED"):
        return "led"
    if d.startswith("D"):
        return "diode"
    if d.startswith("BT"):
        return "batt"
    return "box"


def _tp_svg(pins: list, corners: list, col: str) -> list[str]:
    """Test point: a stem from the pin into the body, ending in a ring."""
    _n, ax, ay, _d = pins[0]
    cx = sum(x for x, _ in corners) / 4
    cy = sum(y for _, y in corners) / 4
    if abs(cx - ax) >= abs(cy - ay):
        ux, uy = (1 if cx > ax else -1), 0
    else:
        ux, uy = 0, (1 if cy > ay else -1)
    r = 5
    ex, ey = ax + ux * 10, ay + uy * 10
    return [f'<line x1="{ax:.1f}" y1="{-ay:.1f}" x2="{ex:.1f}" '
            f'y2="{-ey:.1f}" stroke="{col}" stroke-width="1.2"/>',
            f'<circle cx="{ex + ux * r:.1f}" cy="{-(ey + uy * r):.1f}" '
            f'r="{r}" fill="#fff" stroke="{col}" stroke-width="1.4"/>']


def _passive_svg(kind: str, pins: list, col: str) -> list[str]:
    """Draw the conventional glyph BETWEEN the part's two real pins."""
    (_n1, ax, ay, _d1), (_n2, bx, by, _d2) = pins[0], pins[1]
    vert = abs(by - ay) >= abs(bx - ax)
    mx, my = (ax + bx) / 2, (ay + by) / 2
    # unit vector along the part, and its perpendicular
    ux, uy = (0, 1) if vert else (1, 0)
    px, py = (1, 0) if vert else (0, 1)
    out: list[str] = []

    def line(x1, y1, x2, y2, w=1.2):
        out.append(f'<line x1="{x1:.1f}" y1="{-y1:.1f}" x2="{x2:.1f}" '
                   f'y2="{-y2:.1f}" stroke="{col}" stroke-width="{w}"/>')

    if kind == "res":
        hl, hw = 14, 5          # IEC rectangle
        out.append(
            f'<rect x="{mx - (hw if vert else hl):.1f}" '
            f'y="{-my - (hl if vert else hw):.1f}" '
            f'width="{2 * (hw if vert else hl):.1f}" '
            f'height="{2 * (hl if vert else hw):.1f}" '
            f'fill="#fff" stroke="{col}" stroke-width="1.2"/>')
        line(mx + ux * hl, my + uy * hl, ax, ay)
        line(mx - ux * hl, my - uy * hl, bx, by)
    elif kind == "cap":
        gap, hw = 4, 9          # two parallel plates
        for s in (1, -1):
            cx, cy = mx + ux * gap * s, my + uy * gap * s
            line(cx - px * hw, cy - py * hw, cx + px * hw, cy + py * hw, 1.8)
        line(mx + ux * gap, my + uy * gap, ax, ay)
        line(mx - ux * gap, my - uy * gap, bx, by)
    elif kind == "ind":
        hl = 12                 # ferrite/inductor: 3 humps
        for i in (-1, 0, 1):
            cx, cy = mx + ux * i * 8, my + uy * i * 8
            out.append(
                f'<path d="M {cx - ux * 4:.1f} {-(cy - uy * 4):.1f} '
                f'A 4 4 0 0 1 {cx + ux * 4:.1f} {-(cy + uy * 4):.1f}" '
                f'fill="none" stroke="{col}" stroke-width="1.4"/>')
        line(mx + ux * hl, my + uy * hl, ax, ay)
        line(mx - ux * hl, my - uy * hl, bx, by)
    elif kind in ("diode", "led"):
        hl, hw = 8, 7           # triangle + cathode bar
        tx, ty = mx + ux * hl, my + uy * hl       # anode-side apex base
        out.append(
            f'<polygon points="{tx - px * hw:.1f},{-(ty - py * hw):.1f} '
            f'{tx + px * hw:.1f},{-(ty + py * hw):.1f} '
            f'{mx - ux * hl:.1f},{-(my - uy * hl):.1f}" '
            f'fill="#fff" stroke="{col}" stroke-width="1.2"/>')
        line(mx - ux * hl - px * hw, my - uy * hl - py * hw,
             mx - ux * hl + px * hw, my - uy * hl + py * hw, 1.8)
        line(tx, ty, ax, ay)
        line(mx - ux * hl, my - uy * hl, bx, by)
        if kind == "led":
            for s in (0, 1):
                ox, oy = mx + px * (hw + 4) + ux * s * 5, my + py * (hw + 4)
                line(ox, oy, ox + px * 6 + ux * 4, oy + py * 6 + uy * 4, 1)
    elif kind == "batt":
        for i, hw in ((1, 9), (-1, 5)):
            cx, cy = mx + ux * i * 4, my + uy * i * 4
            line(cx - px * hw, cy - py * hw, cx + px * hw, cy + py * hw,
                 1.8 if i > 0 else 1.2)
        line(mx + ux * 4, my + uy * 4, ax, ay)
        line(mx - ux * 4, my - uy * 4, bx, by)
    return out


def render_live(live: dict, changes: list[dict] | None = None) -> str:
    """SVG of the live sheet with every detected edit ringed in amber."""
    changes = changes or []
    cache = load_cache()
    parts = live.get("parts") or []
    wires = live.get("wires") or []
    markers = live.get("markers") or []

    # designator -> the change texts that touch it, for the hover tooltip
    by_des: dict[str, list[str]] = {}
    loose: list[dict] = []          # marker/wire/net edits with no designator
    for c in changes:
        if c.get("des"):
            by_des.setdefault(c["des"], []).append(c["text"])
        elif c.get("x") is not None:
            loose.append(c)

    geoms = {}
    xs: list[float] = []
    ys: list[float] = []
    for p in parts:
        corners, pins, known = part_geom(p, cache)
        geoms[p["des"]] = (corners, pins, known)
        for cx, cy in corners:
            xs.append(cx)
            ys.append(-cy)
        for _n, px, py, _ed in pins:
            xs.append(px)
            ys.append(-py)
    for w in wires:
        ln = w["line"]
        xs += [ln[0], ln[2]]
        ys += [-ln[1], -ln[3]]
    for m in markers:
        xs.append(m["x"])
        ys.append(-m["y"])
    for f in (live.get("frames") or []):
        if f.get("x") is None:
            continue
        xs += [f["x"], f["x"] + abs(f["w"])]
        ys += [-f["y"], -f["y"] + abs(f["h"])]
    if not xs:
        return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 80">'
                '<text x="10" y="40" font-family="monospace">empty sheet'
                '</text></svg>')

    pad = 140
    vx, vy = min(xs) - pad, min(ys) - pad
    vw, vh = (max(xs) - min(xs)) + 2 * pad, (max(ys) - min(ys)) + 2 * pad
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" '
           f'viewBox="{vx:.0f} {vy:.0f} {vw:.0f} {vh:.0f}" '
           f'font-family="monospace">',
           f'<rect x="{vx:.0f}" y="{vy:.0f}" width="{vw:.0f}" '
           f'height="{vh:.0f}" fill="#fffdf5"/>']

    # Block frames FIRST so everything else draws on top. These are the real
    # sch_PrimitiveRectangle objects read off the sheet -- unlike the plan
    # view, which draws frames the solver WOULD compute and which can overlap
    # at a hand-packed density even when the real ones do not.
    for f in (live.get("frames") or []):
        if f.get("x") is None:
            continue
        w_, h_ = abs(f["w"]), abs(f["h"])
        out.append(f'<rect x="{f["x"]:.0f}" y="{-f["y"]:.0f}" '
                   f'width="{w_:.0f}" height="{h_:.0f}" rx="6" '
                   f'fill="#f4f7fd" stroke="#7a8fb8" stroke-width="1.4" '
                   f'stroke-dasharray="8 5"/>')
    for t in (live.get("texts") or []):
        if t.get("x") is None or not t.get("text"):
            continue
        out.append(f'<text x="{t["x"]:.0f}" y="{-t["y"]:.0f}" '
                   f'font-size="{max(9, t.get("size") or 12):.0f}" '
                   f'font-weight="bold" fill="#4a5f8a">'
                   f'{esc(t["text"])}</text>')

    for w in wires:
        ln = w["line"]
        out.append(f'<line x1="{ln[0]:.0f}" y1="{-ln[1]:.0f}" '
                   f'x2="{ln[2]:.0f}" y2="{-ln[3]:.0f}" '
                   f'stroke="#0a7d29" stroke-width="1.4"/>')

    artwork = schartwork.load_artwork()
    for p in parts:
        corners, pins, known = geoms[p["des"]]
        kind = _glyph_kind(p["des"], len(pins)) if known else "box"
        bb = (min(x for x, _ in corners), min(y for _, y in corners),
              max(x for x, _ in corners), max(y for _, y in corners))
        # pin-verified vendor artwork beats both the box and the heuristic
        # passive glyphs; pin dots + labels below still overlay it
        art_g = schartwork.group(artwork.get(p.get("lcsc") or ""),
                                 p["x"], p["y"], p.get("rot", 0),
                                 bool(p.get("mirror")))
        if art_g:
            out.append(art_g)
        elif kind == "box":
            pts = " ".join(f"{x:.0f},{-y:.0f}" for x, y in corners)
            fill = "#fdf1ec" if known else "#eceff4"
            out.append(f'<polygon points="{pts}" fill="{fill}" '
                       f'stroke="#8a1010" stroke-width="1.2"/>')
            # PIN LEGS: run from the pin dot back to the body edge on its exit
            # side, so a pin never floats detached from its block (the live
            # view previously drew bare dots -- user-caught 2026-08-03).
            for _num, px, py, ed in pins:
                if ed is None or ed not in _LEG_DIR:
                    continue
                sdx, sdy = _LEG_DIR[ed]
                edge = ((bb[2] if sdx > 0 else bb[0]) if sdx
                        else (bb[3] if sdy > 0 else bb[1]))
                ix = edge if sdx else px
                iy = edge if sdy else py
                if (px - ix) * sdx + (py - iy) * sdy <= 0:   # dot inside body
                    ix, iy = px - sdx * 10, py - sdy * 10
                out.append(f'<line x1="{px:.0f}" y1="{-py:.0f}" '
                           f'x2="{ix:.0f}" y2="{-iy:.0f}" '
                           f'stroke="#8a1010" stroke-width="1.1"/>')
        elif kind == "tp":
            out += _tp_svg(pins, corners, "#8a1010")
        else:
            out += _passive_svg(kind, pins, "#8a1010")
        for _num, px, py, _ed in pins:
            out.append(f'<circle cx="{px:.0f}" cy="{-py:.0f}" r="1.6" '
                       f'fill="#8a1010"/>')
        top = min(-y for _x, y in corners)
        cxm = sum(x for x, _y in corners) / 4
        out.append(f'<text x="{cxm:.0f}" y="{top - 12:.0f}" '
                   f'font-size="{DES_FONT}" font-weight="bold" '
                   f'text-anchor="middle" fill="#111">'
                   f'{esc(p["des"])}</text>')
        sub = p.get("value") or ((cache_entry(p, cache) or {})
                                 .get("name") or p.get("lcsc") or "")
        if sub:
            out.append(f'<text x="{cxm:.0f}" y="{top - 3:.0f}" font-size="6" '
                       f'text-anchor="middle" fill="#666">{esc(sub)}</text>')
        if not known:
            out.append(f'<text x="{cxm:.0f}" y="{top + 12:.0f}" font-size="6" '
                       f'text-anchor="middle" fill="#8a6d00">not in symbol '
                       f'cache</text>')

    for m in markers:
        kind = _kind(m.get("kind"))
        rot = ROT_READ.get(int(m.get("rot") or 0) % 360,
                           int(m.get("rot") or 0) % 360)
        x1, y1 = m["x"], m["y"]
        if kind in _FLAG_DIR:
            dx, dy = _FLAG_DIR[kind][rot]
            col = "#333" if kind == "Ground" else "#b02020"
            x2, y2 = x1 + dx * 10, y1 + dy * 10
            px_, py_ = -dy, dx
            out.append(f'<line x1="{x1:.0f}" y1="{-y1:.0f}" x2="{x2:.0f}" '
                       f'y2="{-y2:.0f}" stroke="{col}" stroke-width="1.2"/>')
            if kind == "Ground":
                for i, half in enumerate((9, 6, 3)):
                    ox, oy = x2 + dx * i * 3, y2 + dy * i * 3
                    out.append(
                        f'<line x1="{ox - px_ * half:.0f}" '
                        f'y1="{-(oy - py_ * half):.0f}" '
                        f'x2="{ox + px_ * half:.0f}" '
                        f'y2="{-(oy + py_ * half):.0f}" '
                        f'stroke="{col}" stroke-width="1.4"/>')
            else:
                out.append(
                    f'<line x1="{x2 - px_ * 8:.0f}" y1="{-(y2 - py_ * 8):.0f}"'
                    f' x2="{x2 + px_ * 8:.0f}" y2="{-(y2 + py_ * 8):.0f}" '
                    f'stroke="{col}" stroke-width="2"/>')
                out.append(f'<text x="{x2 + dx * 4:.0f}" '
                           f'y="{-(y2 + dy * 12):.0f}" font-size="{NET_FONT}" '
                           f'text-anchor="middle" fill="{col}">'
                           f'{esc(m.get("net"))}</text>')
            continue
        dx, dy = _PORT_DIR.get(rot, (-1, 0))
        if dx:
            bx = x1 + dx * 30
            pts = [(x1, y1), (x1 + dx * 8, y1 + 5), (bx, y1 + 5),
                   (bx, y1 - 5), (x1 + dx * 8, y1 - 5)]
            tx, ty = bx + dx * 3, -(y1 + 3)
            anch, xform = ("start" if dx > 0 else "end"), ""
        else:
            by = y1 + dy * 30
            pts = [(x1, y1), (x1 + 5, y1 + dy * 8), (x1 + 5, by),
                   (x1 - 5, by), (x1 - 5, y1 + dy * 8)]
            tx, ty = x1 + 2.5, -(by + dy * 3)
            anch = "start" if dy > 0 else "end"
            xform = f' transform="rotate(-90 {tx:.0f} {ty:.0f})"'
        s = " ".join(f"{x:.0f},{-y:.0f}" for x, y in pts)
        out.append(f'<polygon points="{s}" fill="#fff" stroke="#7a2fbf" '
                   f'stroke-width="1"/>')
        out.append(f'<text x="{tx:.0f}" y="{ty:.0f}" font-size="{NET_FONT}" '
                   f'text-anchor="{anch}"{xform} fill="#7a2fbf">'
                   f'{esc(m.get("net"))}</text>')

    # ---- the point of this render: SHOW the user's edits ----
    for des, texts in by_des.items():
        g = geoms.get(des)
        if not g:
            continue
        corners = g[0]
        bx0 = min(x for x, _y in corners) - 14
        bx1 = max(x for x, _y in corners) + 14
        by0 = min(-y for _x, y in corners) - 22
        by1 = max(-y for _x, y in corners) + 14
        out.append(f'<rect x="{bx0:.0f}" y="{by0:.0f}" '
                   f'width="{bx1 - bx0:.0f}" height="{by1 - by0:.0f}" rx="4" '
                   f'fill="none" stroke="#e08a00" stroke-width="2.5">'
                   f'<title>{esc(" | ".join(texts))}</title></rect>')
    for c in loose:
        out.append(f'<circle cx="{c["x"]:.0f}" cy="{-c["y"]:.0f}" r="16" '
                   f'fill="none" stroke="#e08a00" stroke-width="2.5">'
                   f'<title>{esc(c["text"])}</title></circle>')

    out.append("</svg>")
    return "\n".join(out)


def main() -> int:
    console_utf8()
    ap = argparse.ArgumentParser()
    ap.add_argument("live")
    ap.add_argument("-o", "--out", default="")
    ap.add_argument("--changes", default="",
                    help="changes.json from schwatch (default: alongside)")
    a = ap.parse_args()
    live_path = pathlib.Path(a.live)
    live = json.loads(live_path.read_text(encoding="utf-8"))
    ch_path = (pathlib.Path(a.changes) if a.changes
               else live_path.parent / "changes.json")
    changes = []
    if ch_path.is_file():
        changes = json.loads(ch_path.read_text(encoding="utf-8"))\
            .get("changes", [])
    svg = render_live(live, changes)
    out = pathlib.Path(a.out) if a.out \
        else live_path.parent / "live-preview.svg"
    out.write_text(svg, encoding="utf-8")
    print(f"wrote {out} -- {len(live.get('parts') or [])} parts, "
          f"{len(changes)} change(s) ringed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
