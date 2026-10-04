#!/usr/bin/env python3
"""dsngen.py -- build a Specctra DSN of the LIVE PCB for the Freerouting oracle.

Why this exists: `pcb_ManufactureData.getDsnFile()` returns undefined on
V3.2.149 (verified 2026-08-19 while getBomFile worked in the same call), so
the place->route->score loop (knowledge/pcb-layout-methodology.md section 6)
needs its own exporter. Everything the router cares about is reachable over
the bridge: pad geometry+net via pcb_PrimitivePad, the outline via BOARD_OUTLINE
lines, copper count via pcb_Layer.

Representation trick: ONE image ("BOARD") placed at the origin, containing
every pad as a pin at its ABSOLUTE coordinates. Freerouting routes geometry +
netlist; component grouping is irrelevant to the oracle, and this removes all
rotation/association math. Canvas units are mil (0.1 mil quantum); mm = mil *
0.0254 exactly, same origin.

Modelling choices (oracle, not fab):
  - GND is excluded from the network: it ships as pour/plane, and routing it
    as traces would distort the score placement is judged by.
  - Rails (+3V3/+5V/...) route at 0.5 mm in a `power` class; signals 0.25 mm,
    clearance 0.2 mm (house 8 mil).
  - Pads with a drill (hole>0) get shapes on BOTH copper layers; NPTH pads
    (hole, no net) become circular keepouts (mounting holes).
  - Vias: 0.6/0.3 mm, both layers.

Usage:
    python dsngen.py                       # export the active PCB -> .tmp/board.dsn
"""
from __future__ import annotations

import json
import math
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from edabridge import ex, exj, preflight, DOC_PCB  # noqa: E402

MIL = 0.0254          # mm per canvas unit
UM = 1000.0           # DSN unit: um; coords = mm * UM

POWER_NETS = {"+3V3", "+5V", "3V3_SENS", "3V3_GNSS", "VBAT", "VBAT_COIN",
              "PICO_3V3_OUT"}
PLANE_NETS = {"GND"}
# --planes "GND,+3V3,+5V" overrides: model those nets as inner planes
# (excluded from the routed network) to test a power-plane stackup


def read_pads() -> list[dict]:
    ids = exj("return await eda.pcb_PrimitivePad.getAllPrimitiveId();",
              timeout=120) or []
    pads = []
    for k in range(0, len(ids), 40):
        chunk = json.dumps(ids[k:k + 40])
        pads += exj("""
const ids = %s;
const out = [];
for (const id of ids) {
  const p = await eda.pcb_PrimitivePad.get(id);
  if (!p) continue;
  out.push({id, x: p.x, y: p.y, net: p.net || null,
            pad: p.pad || null, hole: p.hole || null,
            rot: p.rotation || 0, layer: p.layer});
}
return out;""" % chunk, timeout=180) or []

    # pcb_PrimitivePad.rotation is ABSOLUTE and in RADIANS (verified on the
    # Pico: pd.rotation == -1.5708 with the part at -90 deg while pad[3] is
    # 0), so no component-rotation fold is needed -- just convert. A
    # degree-based modulo never fires on a radian value, which left every
    # rotated part's pads turned 90 deg in the model: 38 phantom overlaps on
    # U1 alone, and the router permanently refused every pin they trapped.
    for p in pads:
        p["rot"] = round(math.degrees(p["rot"] or 0)) % 360
    return pads


def read_outline_mm() -> list[list[float]]:
    """Board outline in mm.

    TWO forms, and this only handled one until 2026-08-25. An outline drawn
    as a rounded rectangle is ONE POLY record of polyType BOARD_OUTLINE, not
    a chain of layer-11 lines -- stratos2 has 82 lines on the board and ZERO
    of them on BOARD_OUTLINE, so the line query returned [] and dsngen died
    in chain() with "pop from empty list" on a board whose outline placescore
    reads perfectly. placescore already carries the fallback; importing it is
    the fix, because two readers of the same geometry is how they drift.
    """
    import placescore as _ps
    # one reader for all three outline forms (polyline / line chain / BOARD
    # record) -- placescore.read_outline_live, since 2026-09-18
    segs = _ps.read_outline_live()
    if segs:
        return [[v * MIL for v in s] for s in segs]
    snap = _ps.read_live()
    got = snap.get("outline_segments_mm") or []
    if not got:
        raise SystemExit("no board outline found (neither layer-11 lines nor "
                         "a BOARD poly record) -- draw one with outlinegen.py")
    return [list(s) for s in got]


def chain(segs: list[list[float]], tol: float = 0.02) -> list[tuple[float, float]]:
    """Order unordered outline segments into one closed polyline."""
    left = [tuple(s) for s in segs]
    x1, y1, x2, y2 = left.pop(0)
    pts = [(x1, y1), (x2, y2)]
    while left:
        tail = pts[-1]
        for i, (a, b, c, d) in enumerate(left):
            if abs(a - tail[0]) < tol and abs(b - tail[1]) < tol:
                pts.append((c, d)); left.pop(i); break
            if abs(c - tail[0]) < tol and abs(d - tail[1]) < tol:
                pts.append((a, b)); left.pop(i); break
        else:
            raise SystemExit(f"outline does not chain: {len(left)} segment(s) "
                             "unreachable -- is the outline a single loop?")
    return pts


def main(argv: list[str]) -> int:
    # default under .tmp/: the DSN is a regenerable intermediate for the
    # Freerouting oracle, and AGENTS.md's artifact rule is that nothing but
    # source lands in the repo root.
    if "-o" in argv:
        out_path = pathlib.Path(argv[argv.index("-o") + 1])
    else:
        out_path = pathlib.Path(".tmp") / "board.dsn"
        out_path.parent.mkdir(parents=True, exist_ok=True)
    global PLANE_NETS
    if "--planes" in argv:
        PLANE_NETS = set(argv[argv.index("--planes") + 1].split(","))
    preflight()
    doc = exj("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
              "return i ? {t: i.documentType, u: i.uuid} : null;", timeout=30)
    if not doc or doc["t"] != DOC_PCB:
        sys.exit("active document is not a PCB")

    pads = read_pads()
    outline = chain(read_outline_mm())
    print(f"{len(pads)} pad(s), outline {len(outline)} vertice(s)")

    # POLYGON pads (USB-C shell anchors) carry a coordinate ring instead of
    # w/h; the oracle only needs their extent, so use the ring's bbox.
    def shape3(p):
        s = (p["pad"] or ["RECT", 40, 40])[:3]
        if str(s[0]).upper() == "POLYGON" and hasattr(s[1], "__len__"):
            pts = [v for v in s[1] if isinstance(v, (int, float))]
            xs, ys = pts[0::2], pts[1::2]
            return ["RECT", max(xs) - min(xs), max(ys) - min(ys)]
        return s

    # Footprints stack NETLESS pads on real ones (Pico castellations, XH
    # anchors). As separate obstacles they trap the netted pin in a standing
    # clearance violation and the router refuses it forever (verified: 101
    # such pairs == Freerouting's constant violation count, and every
    # unroutable net had a pin inside one). Physically it is one copper
    # feature, so a netless pad inherits the net of any netted pad it
    # overlaps (skipped if it touches two different nets).
    def box(p):
        s = shape3(p)
        w, h = s[1] * MIL, s[2] * MIL
        if p["rot"] % 180 == 90:
            w, h = h, w
        x, y = p["x"] * MIL, p["y"] * MIL
        return (x - w/2, y - h/2, x + w/2, y + h/2)
    netted = [(box(p), p["net"]) for p in pads if p["net"]]
    fixed = 0
    for p in pads:
        if p["net"]:
            continue
        b = box(p)
        touch = {n for (a0, b0, a1, b1), n in netted
                 if b[0] < a1 and b[2] > a0 and b[1] < b1 and b[3] > b0}
        if len(touch) == 1:
            p["net"] = touch.pop()
            fixed += 1
    print(f"  {fixed} netless stacked pad(s) inherited their host net")

    # ---- classify + dedupe padstacks -------------------------------------
    padstacks: dict[tuple, str] = {}
    pins, keepouts = [], []
    nets: dict[str, list[str]] = {}
    for i, p in enumerate(pads):
        shape = shape3(p)
        kind, w, h = shape[0], shape[1] * MIL, shape[2] * MIL
        if p["rot"] % 180 == 90:
            w, h = h, w
        hole = 0.0
        if p["hole"]:
            hd = p["hole"][1] if isinstance(p["hole"], (list, tuple)) else p["hole"]
            try:
                hole = float(hd) * MIL
            except (TypeError, ValueError):
                hole = 0.0
        x, y = p["x"] * MIL, p["y"] * MIL
        if hole > 0 and not p["net"]:
            keepouts.append((x, y, max(w, h) / 2))
            continue
        th = hole > 0
        # a SQUARE pad must stay a rect: exporting it as the inscribed
        # circle let the router cut its corners (2026-08-21: vias 0.3 mm
        # inside U1's 3.4 mm square EP). Only truly-round sources collapse.
        key = ("ROUND" if kind in ("ELLIPSE", "ROUND") and abs(w - h) < 1e-3
               else kind, round(w, 3), round(h, 3), th)
        if key not in padstacks:
            padstacks[key] = f"PS{len(padstacks)}"
        pin = f"P{i}"
        pins.append((padstacks[key], pin, x, y))
        if p["net"] and p["net"] not in PLANE_NETS:
            # reference is <instance>-<pin>: the placed instance is B1,
            # BOARD is only the image name (verified: BOARD-* left all
            # pins netless and the router routed 0 items)
            nets.setdefault(p["net"], []).append(f"B1-{pin}")
        elif p["net"] in PLANE_NETS:
            # a pin with NO net assignment does NOT obstruct the router
            # (verified 2026-08-21: FR put a via 0.3 mm INSIDE U1's GND EP
            # and traces across J1's GND pins). Wrap every plane-net pad in
            # its own single-pin net: nothing to route, but a first-class
            # obstacle.
            nets[f"PLANEPAD_{i}"] = [f"B1-{pin}"]

    obstacles = {k: v for k, v in nets.items() if k.startswith("PLANEPAD_")}
    real = {k: v for k, v in nets.items() if k not in obstacles}
    routable = {k: v for k, v in real.items() if len(v) >= 2}
    dropped = {k: len(v) for k, v in real.items() if len(v) < 2}
    if dropped:
        print(f"  dropped {len(dropped)} single-pin net(s): "
              + ", ".join(sorted(dropped)[:8]) + ("..." if len(dropped) > 8 else ""))
    print(f"  {len(routable)} routable net(s), GND excluded (plane), "
          f"{len(obstacles)} plane-pad obstacle net(s), "
          f"{len(keepouts)} NPTH keepout(s), {len(padstacks)} padstack(s)")

    # ---- emit -------------------------------------------------------------
    u = lambda v: str(int(round(v * UM)))
    L = ["(pcb \"oracle\"",
         "  (parser (string_quote \") (space_in_quoted_tokens on)"
         " (host_cad EasyEDA-bridge))",
         "  (resolution um 10)", "  (unit um)", "  (structure"]
    for name in ("F.Cu", "B.Cu"):
        L.append(f"    (layer {name} (type signal))")
    L.append("    (boundary (path pcb 0 "
             + " ".join(f"{u(x)} {u(y)}" for x, y in outline) + "))")
    for x, y, r in keepouts:
        L.append(f"    (keepout \"npth\" (circle F.Cu {u(2*r)} {u(x)} {u(y)}))")
        L.append(f"    (keepout \"npth\" (circle B.Cu {u(2*r)} {u(x)} {u(y)}))")
    L += ["    (rule (width 200) (clearance 150)"
          " (clearance 50 (type smd_smd)))",
          "    (via \"V600\")", "  )", "  (placement",
          "    (component BOARD (place B1 0 0 front 0))", "  )", "  (library",
          "    (image BOARD"]
    for ps, pin, x, y in pins:
        L.append(f"      (pin {ps} {pin} {u(x)} {u(y)})")
    L.append("    )")
    for (kind, w, h, th), name in padstacks.items():
        L.append(f"    (padstack {name}")
        layers = ("F.Cu", "B.Cu") if th else ("F.Cu",)
        for lay in layers:
            if kind == "ROUND":
                L.append(f"      (shape (circle {lay} {u(w)}))")
            else:
                L.append(f"      (shape (rect {lay} {u(-w/2)} {u(-h/2)}"
                         f" {u(w/2)} {u(h/2)}))")
        L.append("      (attach off))")
    L += ["    (padstack V600",
          "      (shape (circle F.Cu 600))",
          "      (shape (circle B.Cu 600))",
          "      (attach off))", "  )", "  (network"]
    for net, members in sorted(routable.items()) + sorted(obstacles.items()):
        q = net.replace("\"", "")
        L.append(f"    (net \"{q}\" (pins " + " ".join(members) + "))")
    # classes from the board's rules-as-code table when present: the router
    # must work with the TRUE widths/clearance or a later width re-stamp
    # eats its margins (verified: +0.05..0.11 mm bumps turned a clean run
    # into 605 sub-4mil DRC violations)
    ncfile = HERE.parent.parent / "boards" / "stratos2-avionics" / \
        "netclasses.json"
    emitted = set()
    if ncfile.exists():
        table = json.loads(ncfile.read_text(encoding="utf-8"))
        clear_um = int(round(table.get("fr_clearance_mil",
            table.get("min_trace_mil", 8)) * 25.4))
        for cls in table.get("classes", []):
            members = [f"\"{n}\"" for n in cls["nets"] if n in routable]
            if not members:
                continue
            w_um = int(round(cls.get("fr_width_mm", cls["width_mm"]) * 1000))
            cname = cls["name"].replace("-", "_")
            L.append(f"    (class {cname} " + " ".join(members)
                     + f" (rule (width {w_um}) (clearance {clear_um})))")
            emitted.update(n for n in cls["nets"] if n in routable)
    rest = [f"\"{n}\"" for n in sorted(routable) if n not in emitted]
    if rest:
        L.append("    (class default_rest " + " ".join(rest)
                 + " (rule (width 203) (clearance 203)))")
    L.append("  )")
    # ---- existing copper as FIXED wiring ---------------------------------
    # Deliberately-routed intent nets (tracegen) must be visible to the
    # router as routed copper, or it routes other nets straight through
    # them and the SES import creates shorts. (type protect) = immovable.
    seg_js = """
const out = [];
for (const id of await eda.pcb_PrimitiveLine.getAllPrimitiveId()) {
  const l = await eda.pcb_PrimitiveLine.get(id);
  if (l && (l.layer === 1 || l.layer === 2) && l.net)
    out.push([l.layer, l.net, l.lineWidth, l.startX, l.startY, l.endX, l.endY]);
}
return out;"""
    segs = exj(seg_js, timeout=300) or []
    fixed = 0
    if segs:
        L.append("  (wiring")
        plane_ko = []
        for lay, net, w, x1, y1, x2, y2 in segs:
            if net not in routable:
                # a PLANE net's tracks (GND drops, rail stubs) are still copper every routable net must clear:
                # ship them as keepouts, or the router lays copper across them and the SES import shorts
                # (stratos2-comms-v2 2026-10-04: 761 routable segments exported, ~300 GND/rail ones silently not)
                if net in PLANE_NETS:
                    plane_ko.append((lay, w * MIL, x1 * MIL, y1 * MIL, x2 * MIL, y2 * MIL))
                continue
            lname = "F.Cu" if lay == 1 else "B.Cu"
            q = net.replace('"', "")
            # line coords/width arrive in canvas MIL; u() expects mm
            L.append(f"    (wire (path {lname} {u(w * MIL)} {u(x1 * MIL)}"
                     f" {u(y1 * MIL)} {u(x2 * MIL)} {u(y2 * MIL)})"
                     f" (net \"{q}\") (type protect))")
            fixed += 1
        # existing vias must ship too, or the router lays copper against
        # their barrels (verified 2026-08-21: XOUT and QSPI_SD3 landed
        # sub-clearance on +1V1/+3V3 vias invisible to the DSN). V600
        # slightly overstates the two 0.4 mm USB vias -- conservative.
        via_js = """
const out = [];
for (const id of await eda.pcb_PrimitiveVia.getAllPrimitiveId()) {
  const v = await eda.pcb_PrimitiveVia.get(id);
  if (v && v.net) out.push([v.net, v.x, v.y, v.diameter]);
}
return out;"""
        fvias = 0
        plane_vias = []
        for net, x, y, *dia in (exj(via_js, timeout=300) or []):
            if net not in routable:
                if net in PLANE_NETS:
                    plane_vias.append((x * MIL, y * MIL, (dia[0] if dia and dia[0] else 24) * MIL))
                continue
            q = net.replace('"', "")
            L.append(f"    (via V600 {u(x * MIL)} {u(y * MIL)}"
                     f" (net \"{q}\") (type protect))")
            fvias += 1
        L.append("  )")
        print(f"  {fixed} existing segment(s) + {fvias} via(s) "
              "exported as fixed wiring")
        # plane-net copper as keepouts, inserted into the structure section (before its closing paren)
        ko = []
        for lay, w, x1, y1, x2, y2 in plane_ko:
            lname = "F.Cu" if lay == 1 else "B.Cu"
            dx, dy = x2 - x1, y2 - y1
            ln = (dx * dx + dy * dy) ** 0.5
            hw = w / 2
            if ln < 1e-6:
                ko.append(f"    (keepout \"pl\" (circle {lname} {u(w)} {u(x1)} {u(y1)}))")
                continue
            nx, ny = -dy / ln * hw, dx / ln * hw
            ex, ey = dx / ln * hw, dy / ln * hw
            pts = [(x1 - ex + nx, y1 - ey + ny), (x2 + ex + nx, y2 + ey + ny),
                   (x2 + ex - nx, y2 + ey - ny), (x1 - ex - nx, y1 - ey - ny)]
            ko.append(f"    (keepout \"pl\" (polygon {lname} 0 " + " ".join(f"{u(a)} {u(b)}" for a, b in pts)
                      + f" {u(pts[0][0])} {u(pts[0][1])}))")
        for x, y, d in plane_vias:
            for lname in ("F.Cu", "B.Cu"):
                ko.append(f"    (keepout \"pv\" (circle {lname} {u(d)} {u(x)} {u(y)}))")
        if ko:
            si = next(i for i, ln_ in enumerate(L) if ln_.strip().startswith("(via \"V600\")"))
            L[si:si] = ko
        print(f"  {len(plane_ko)} plane-net segment(s) + {len(plane_vias)} plane-net via(s) exported as keepouts")
    L.append(")")
    out_path.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"-> {out_path}  ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
