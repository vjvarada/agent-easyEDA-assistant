#!/usr/bin/env python3
"""dsngen_k.py -- Specctra DSN of a `.kicad_pcb` for Freerouting, files-first (no pcbnew;
KiCad's own DSN export is GUI-only on 10.x).

    python dsngen_k.py --board <b> [-o .tmp/<b>.dsn] [--planes GND] [--route-planes]
                       [--ignore NET,...] [--ignore-classes CLASS,...]

Same representation trick as the EasyEDA `dsngen.py`: ONE image "BOARD" placed at the origin
carrying every pad as a pin at its ABSOLUTE board position (pin ref `B1-P<i>`), so no
component/rotation math is re-derived here -- `kicadpcb.footprint_pads_world()` (contract E2b)
is the only place that knows the pad transform. Units um at resolution 10; **y is negated**
(Specctra is y-up, KiCad y-down; KiCad's own exporter does the same), and `sesimport_k` negates
back.

What the router sees (rules come from the PROJECT, i.e. what netrules_k wrote, so Freerouting,
KiCad's finisher and DRC read one set of numbers):
  * copper layers in stack order from the board's layer table;
  * the Edge.Cuts ring as the boundary (arcs sampled, 8 chords each);
  * every netted pad as a pin: circle / oval (Specctra `path`) / everything else as its rect
    bbox (rotated 90/270 swap w,h; other angles take the rotated bbox, conservative);
  * NPTH pads (mounting holes) as circular keepouts on every copper layer;
  * one net per routable net; `plane` nets (netclasses.json `plane.nets`, default GND) and every
    ignored net become one single-pin obstacle net per pad -- a pin with NO net does not
    obstruct Freerouting (verified on EasyEDA boards 2026-08-21), so this keeps the router off
    the GND pads without routing GND;
  * `(class ...)` per KiCad net class with `(rule (width) (clearance))` from the .kicad_pro,
    nets without an assignment in the Default class;
  * existing segments/vias of routable nets as `(wiring ... (type protect))` -- immovable, so a
    hand-routed intent net or an earlier per-class pass is honoured, not routed through.

Also writes `<out>.meta.json` (scale, layer names, via size/drill, routable/ignored nets) which
`sesimport_k` reads instead of guessing.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
import kicadboard as kb  # noqa: E402
import kicadpcb as kp  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
UM = 1000.0


def u(v_mm: float) -> str:
    return str(int(round(v_mm * UM)))


def uy(v_mm: float) -> str:
    return u(-v_mm)


# --------------------------------------------------------------------------- board readers

from kicadboard import copper_layers  # noqa: E402,F401  (re-exported: stitchvias_k/tracegen_k import it from here)


def arc_points(a, m, b, n: int = 8) -> list[tuple[float, float]]:
    """Sample a KiCad three-point arc (start, mid, end) into n chords."""
    ax, ay = a; mx, my = m; bx, by = b
    d = 2 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my))
    if abs(d) < 1e-9:
        return [a, b]
    ux = ((ax * ax + ay * ay) * (my - by) + (mx * mx + my * my) * (by - ay) + (bx * bx + by * by) * (ay - my)) / d
    uy_ = ((ax * ax + ay * ay) * (bx - mx) + (mx * mx + my * my) * (ax - bx) + (bx * bx + by * by) * (mx - ax)) / d
    r = math.hypot(ax - ux, ay - uy_)
    t0, tm, t1 = (math.atan2(p[1] - uy_, p[0] - ux) for p in (a, m, b))
    # direction: go from t0 through tm to t1
    def fwd(x, y):  # ccw distance
        return (y - x) % (2 * math.pi)
    ccw = fwd(t0, tm) < fwd(t0, t1)
    span = fwd(t0, t1) if ccw else -fwd(t1, t0)
    return [(ux + r * math.cos(t0 + span * k / n), uy_ + r * math.sin(t0 + span * k / n)) for k in range(n + 1)]


def outline_segments(pcb: kd.Pcb) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    segs = []
    for g in pcb.graphics("Edge.Cuts"):
        t = kd.tag(g)
        f = lambda tag: tuple(float(v) for v in kd.atoms(kd.first(g, tag))[:2])
        if t == "gr_line":
            segs.append((f("start"), f("end")))
        elif t == "gr_arc":
            pts = arc_points(f("start"), f("mid"), f("end"))
            segs += list(zip(pts, pts[1:]))
        elif t == "gr_rect":
            (x0, y0), (x1, y1) = f("start"), f("end")
            ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
            segs += list(zip(ring, ring[1:]))
        elif t == "gr_poly":
            pp = kd.first(g, "pts")
            pts = [tuple(float(v) for v in kd.atoms(xy)[:2]) for xy in kd.all_(pp, "xy")] if pp else []
            if pts:
                segs += list(zip(pts, pts[1:] + pts[:1]))
    return segs


def chain(segs, tol: float = 0.02) -> list[tuple[float, float]]:
    left = list(segs)
    if not left:
        sys.exit("no Edge.Cuts outline -- draw one with outlinegen_k.py")
    a, b = left.pop(0)
    pts = [a, b]
    while left:
        tail = pts[-1]
        for i, (p, q) in enumerate(left):
            if abs(p[0] - tail[0]) < tol and abs(p[1] - tail[1]) < tol:
                pts.append(q); left.pop(i); break
            if abs(q[0] - tail[0]) < tol and abs(q[1] - tail[1]) < tol:
                pts.append(p); left.pop(i); break
        else:
            sys.exit(f"outline does not chain: {len(left)} segment(s) unreachable")
    if abs(pts[0][0] - pts[-1][0]) < tol and abs(pts[0][1] - pts[-1][1]) < tol:
        pts.pop()
    return pts


def project_rules(board: str, pcb: kd.Pcb) -> dict:
    """{'default': {...}, 'classes': {name: {...}}, 'assign': {net: class}, 'via': (size, drill)}"""
    pro_p = kicadlib.board_dir(board) / f"{board}.kicad_pro"
    pro = kd.load_pro(pro_p) if pro_p.exists() else {}
    ns = pro.get("net_settings") or {}
    classes = {c["name"]: dict(c) for c in ns.get("classes", [])}
    default = classes.get("Default") or {"track_width": 0.25, "clearance": 0.2, "via_diameter": 0.6, "via_drill": 0.3}
    assign = kb.netclass_assignments(pro_p)
    # the project class carries the BOARD clearance (pads included); the routing clearance the
    # router must keep for its own copper is netclasses.json's clearance_mm (netrules_k writes it
    # to the .kicad_dru as a track/via/zone rule) -- give Freerouting that one
    nc_p = kicadlib.board_dir(board) / "netclasses.json"
    if nc_p.exists():
        nc = json.loads(nc_p.read_text(encoding="utf-8"))
        for c in list(nc.get("classes") or []) + ([nc["plane"]] if nc.get("plane") else []):
            if c.get("name") in classes and c.get("clearance_mm"):
                classes[c["name"]]["clearance"] = float(c["clearance_mm"])
    return {"default": default, "classes": classes, "assign": assign,
            "via": (float(default.get("via_diameter", 0.6)), float(default.get("via_drill", 0.3)))}


# --------------------------------------------------------------------------- main

def build(board: str, planes: set[str], ignore: set[str], ignore_classes: set[str], route_planes: bool,
          max_width: float | None = None) -> tuple[str, dict]:
    pcb = kd.Pcb(kicadlib.board_dir(board) / f"{board}.kicad_pcb")
    layers = copper_layers(pcb)
    if not layers:
        sys.exit("board has no copper layers")
    # the GND plane layer is not a routing layer: netclasses.json autorouter.layers lists the
    # layers the router may use; every other copper layer is exported (type power), which
    # Freerouting treats as a plane and never routes on (a plane with signal traces through it
    # is no plane: 9 unreachable GND pads and 4 starved thermals on the composed n600)
    _nc_p = kicadlib.board_dir(board) / "netclasses.json"
    _nc = json.loads(_nc_p.read_text(encoding="utf-8")) if _nc_p.exists() else {}
    route_layers = set(((_nc.get("autorouter") or {}).get("layers") or layers))
    rules = project_rules(board, pcb)
    if max_width:
        # cap the ROUTING width: a 3 mm power class cannot be threaded between 0.5 mm-pitch parts,
        # and its copper comes from powerpoly_k's polygon poured over the route afterwards
        for c in rules["classes"].values():
            c["track_width"] = min(float(c.get("track_width", 0.25)), max_width)
        rules["default"]["track_width"] = min(float(rules["default"].get("track_width", 0.25)), max_width)
    for c in ignore_classes:
        ignore |= {n for n, cl in rules["assign"].items() if cl == c}
    if route_planes:
        planes = set()
    outline = chain(outline_segments(pcb))

    padstacks: dict[tuple, str] = {}
    pins, keepouts = [], []
    # PAD-ENTRY CAP. A wire enters a pin along the pin's axis; its edge must clear the neighbouring
    # pin by the board floor, so the widest wire a pin admits is 2 * (distance from the pin centre
    # to the nearest foreign pad's edge - clearance). Freerouting does NOT neck a class-width wire
    # down to that (n600 U1, 0.5 mm pitch: every 1 mm power/charge-pump pin stayed unrouted while
    # its 0.25-0.3 mm neighbours routed), so a net whose pins admit less than its class width is
    # routed in a derived class at the cap; the polygon poured afterwards supplies the copper.
    floor_clr = float(rules["default"].get("clearance", 0.2))
    min_w = float(rules["default"].get("track_width", 0.25))
    net_cap: dict[str, float] = {}
    nets: dict[str, list[str]] = {}
    obstacles: dict[str, list[str]] = {}
    obstacle_class: dict[str, str] = {}  # an obstacle pad keeps its real net's class, so its clearance holds
    from viaclear_k import pad_shape as _ps
    from coppergen_k import via_uuid as _via_uuid
    _shapes: dict[int, object] = {}

    def _shape(q):
        if id(q) not in _shapes:
            _shapes[id(q)] = _ps(q)
        return _shapes[id(q)]
    i = 0
    for fp in pcb.footprints():
        info = kp.footprint_info(fp)
        fpads = kp.footprint_pads_world(fp)
        for p in fpads:
            pn = p["net"][1] if p["net"] else ""
            if not pn or pn.startswith("unconnected-"):
                continue
            px, py = float(p["wx"]), float(p["wy"])
            best = None
            for q in fpads:
                qn = q["net"][1] if q["net"] else ""
                if q is p or qn == pn:
                    continue
                d = ((float(q["wx"]) - px) ** 2 + (float(q["wy"]) - py) ** 2) ** 0.5 - max(float(q["w"]), float(q["h"])) / 2
                best = d if best is None else min(best, d)
            if best is not None:
                cap = max(min_w, 2 * (best - floor_clr))
                net_cap[pn] = min(net_cap.get(pn, 1e9), cap)
        for p in fpads:
            i += 1
            net = p["net"][1] if p["net"] else ""
            if net and any(q is not p and (q["net"][1] if q["net"] else "") == net and _shape(q).area > _shape(p).area + 1e-6
                           and _shape(q).intersection(_shape(p)).area > 0.5 * _shape(p).area for q in fpads):
                continue   # a pad mostly inside a bigger same-net pad of its own footprint (PowerPAK's second "8", the
                           # tab's pin stubs): ONE pin, not two overlapping ones Freerouting counts as a violation
            w, h, rot = float(p["w"]), float(p["h"]), float(p["rot"]) % 360
            if p["kind"] == "np_thru_hole" or (p["drill"] and not net and p["kind"] != "smd"):
                keepouts.append((p["wx"], p["wy"], max(w, h) / 2))
                continue
            through = p["kind"] == "thru_hole"
            if through:
                lays = tuple(layers)
            else:
                lays = ("B.Cu",) if any(str(l) == "B.Cu" for l in p["layers"]) else ("F.Cu",)
            shape = p["shape"]
            if shape == "circle" or (shape == "oval" and abs(w - h) < 1e-6):
                key = ("circle", round(w, 3), 0.0, lays)
            elif shape == "oval":
                if rot % 180 == 90:
                    w, h = h, w
                key = ("oval", round(w, 3), round(h, 3), lays) if rot % 90 == 0 else ("rect",) + _rot_bbox(w, h, rot) + (lays,)
            elif shape == "custom":
                # a custom pad's (size) is its ANCHOR (0.2 x 0.2 on the USB-C shell pads): exported as
                # that, the 2.5 x 1.4 mm GND shell pad was a dot and Freerouting dropped a VBUS via on
                # it (2026-09-17, run 2). The real polygon's bounding box, at the box's own centre.
                bx0, by0, bx1, by1 = _shape(p).bounds
                w, h = bx1 - bx0, by1 - by0
                p = dict(p, wx=(bx0 + bx1) / 2.0, wy=(by0 + by1) / 2.0)
                key = ("rect", round(w, 3), round(h, 3), lays)
            else:
                if rot % 180 == 90:
                    w, h = h, w
                key = ("rect", round(w, 3), round(h, 3), lays) if rot % 90 == 0 else ("rect",) + _rot_bbox(w, h, rot) + (lays,)
            if key not in padstacks:
                padstacks[key] = f"PS{len(padstacks)}"
            pin = f"P{i}"
            pins.append((padstacks[key], pin, p["wx"], p["wy"]))
            if not net or net.startswith("unconnected-"):
                obstacles[f"OBST_{i}"] = [f"B1-{pin}"]
            elif net in planes or net in ignore:
                oname = f"{'PLANEPAD' if net in planes else 'IGNPAD'}_{i}"
                obstacles[oname] = [f"B1-{pin}"]
                obstacle_class[oname] = rules["assign"].get(net, "Default")
            else:
                nets.setdefault(net, []).append(f"B1-{pin}")
    routable = {n: m for n, m in nets.items() if len(m) >= 2}
    single = [n for n, m in nets.items() if len(m) < 2]
    for n in single:
        obstacles[f"SINGLE_{n}"] = nets[n]
        obstacle_class[f"SINGLE_{n}"] = rules["assign"].get(n, "Default")

    d = rules["default"]
    # The DSN clearance is what Freerouting KEEPS; KiCad then checks the board floor. Equal
    # numbers fail on rounding (run 2: 16 Freerouting violations at 0.151 against 0.152, and it
    # stalls on every net near one). netclasses.json fr_clearance_mil (6.3 mil = 0.160) is the
    # router's own figure, kept just above the 0.152 floor.
    _frc = float(_nc.get("fr_clearance_mil") or 0) * 0.0254 if _nc else 0.0
    if _frc > float(d.get("clearance", 0.2)):
        d = dict(d, clearance=round(_frc, 4))
    via_size, via_drill = rules["via"]
    via_name = f"V{int(round(via_size * 1000))}"
    # every distinct via a class declares becomes its own padstack; the class's `(circuit
    # (use_via ...))` (KiCad's own DSN export writes the same) makes Freerouting use it
    via_sets: dict[str, tuple[float, float]] = {via_name: (via_size, via_drill)}
    class_via: dict[str, str] = {}
    for cname, c in rules["classes"].items():
        vd, vh = float(c.get("via_diameter", via_size) or via_size), float(c.get("via_drill", via_drill) or via_drill)
        nm = f"V{int(round(vd * 1000))}"
        via_sets.setdefault(nm, (vd, vh))
        class_via[cname] = nm
    for v in pcb.vias():   # existing vias (protected wiring) need their padstack declared too
        vsz, vdr = kd.first(v, "size"), kd.first(v, "drill")
        if vsz is not None:
            via_sets.setdefault(f"V{int(round(float(vsz[1]) * 1000))}", (float(vsz[1]), float(vdr[1]) if vdr is not None else via_drill))
    L = ['(pcb "kicad-oracle"',
         '  (parser (string_quote ") (space_in_quoted_tokens on) (host_cad KiCad-files-first))',
         "  (resolution um 1)", "  (unit um)", "  (structure"]  # values ARE um: with `um 10` Freerouting read 250 as 0.0625 mm
    for name in layers:
        L.append(f"    (layer {name} (type {'signal' if name in route_layers else 'power'}))")
    L.append("    (boundary (path pcb 0 " + " ".join(f"{u(x)} {uy(y)}" for x, y in outline) + "))")
    for x, y, r in keepouts:
        for lay in layers:
            L.append(f'    (keepout "npth" (circle {lay} {u(2 * r)} {u(x)} {uy(y)}))')
    pv_keepouts: list[str] = []
    for v in pcb.vias():
        a = kd.atoms(kd.first(v, "at")); vu = kd.first(v, "uuid"); vsz = kd.first(v, "size")
        if vu is not None and str(kd.atoms(vu)[0]) == _via_uuid("powerpoly", float(a[0]), float(a[1])):
            dia = (float(vsz[1]) if vsz is not None else via_size) + 2 * float(d.get("clearance", 0.2))
            for lay in layers:
                pv_keepouts.append(f'    (keepout "via" (circle {lay} {u(dia)} {u(float(a[0]))} {uy(float(a[1]))}))')
    L += pv_keepouts
    # netted zones on a routing layer -- the power polygons poured BEFORE routing. A routable
    # net's zone is a (plane ...): Freerouting connects the pins it covers and routes only the
    # pins outside it (the thin branches). An obstacle net's zone is a keepout for everyone
    # else on that layer. Plane-net (GND) zones are neither: the fill flows round whatever
    # the router draws through them.
    zone_planes = 0
    zone_wires: list[str] = []
    net_by_idx = {}
    for n in kd.all_(pcb.root, "net"):
        na = kd.atoms(n)
        if len(na) >= 2:
            net_by_idx[int(na[0])] = str(na[1])
    for z in pcb.zones():
        zref = kd._net_ref(kd.first(z, "net"))
        zn = (zref[1] if zref and zref[1] else net_by_idx.get(zref[0] if zref else -1, "")) or ""
        if not zn or zn in planes:
            continue
        zl = kd.first(z, "layers") or kd.first(z, "layer")
        poly = kd.first(z, "polygon")
        if zl is None or poly is None:
            continue
        # the FILLED shape when the zone has been filled: it already clears every foreign pad, via
        # and track, so Freerouting starts with no violation; the outline only as a fallback
        filled: dict[str, list] = {}
        for fpg in kd.all_(z, "filled_polygon"):
            fl = kd.first(fpg, "layer")
            fpts = [kd.atoms(q) for q in kd.all_(kd.first(fpg, "pts"), "xy")]
            if fl is not None and len(fpts) >= 3:
                filled.setdefault(str(kd.atoms(fl)[0]), []).append(fpts)
        outline = [kd.atoms(q) for q in kd.all_(kd.first(poly, "pts"), "xy")]
        for lay in [str(l) for l in kd.atoms(zl)]:
            if lay not in route_layers or lay not in layers:
                continue
            for zpts in (filled.get(lay) or [outline]):
                body = " ".join(f"{u(float(x))} {uy(float(y))}" for x, y in zpts)
                if zn in routable:
                    # NOT a (plane ...): Specctra's plane marks EVERY pin of the net as connected, so
                    # Freerouting never routed the thin branches (run 2, 2026-09-17: +5V 9 and +4V0 4
                    # unconnected items after "0 unrouted"). Protected polygon wiring is copper it
                    # credits only where it actually lies.
                    zone_wires.append(f'    (wire (polygon {lay} 0 {body}) (net "{zn}") (type protect))')
                else:
                    L.append(f'    (keepout "zone" (polygon {lay} 0 {body}))')
                zone_planes += 1
    L += [f"    (rule (width {u(float(d.get('track_width', 0.25)))}) (clearance {u(float(d.get('clearance', 0.2)))})"
          f" (clearance {u(float(d.get('clearance', 0.2)) / 2)} (type smd_smd)))",
          f'    (via "{via_name}")', "  )", "  (placement", "    (component BOARD (place B1 0 0 front 0))", "  )",
          "  (library", "    (image BOARD"]
    for ps, pin, x, y in pins:
        L.append(f"      (pin {ps} {pin} {u(x)} {uy(y)})")
    L.append("    )")
    for key, name in padstacks.items():
        kind, w, h, lays = key
        L.append(f"    (padstack {name}")
        for lay in lays:
            if kind == "circle":
                L.append(f"      (shape (circle {lay} {u(w)}))")
            elif kind == "oval":
                if w >= h:
                    L.append(f"      (shape (path {lay} {u(h)} {u(-(w - h) / 2)} 0 {u((w - h) / 2)} 0))")
                else:
                    L.append(f"      (shape (path {lay} {u(w)} 0 {u(-(h - w) / 2)} 0 {u((h - w) / 2)}))")
            else:
                L.append(f"      (shape (rect {lay} {u(-w / 2)} {u(-h / 2)} {u(w / 2)} {u(h / 2)}))")
        L.append("      (attach off))")
    for nm, (vd, _vh) in via_sets.items():
        L.append(f"    (padstack {nm}")
        for lay in layers:
            L.append(f"      (shape (circle {lay} {u(vd)}))")
        L.append("      (attach off))")
    L += ["  )", "  (network"]
    for net, members in sorted(routable.items()) + sorted(obstacles.items()):
        L.append(f'    (net "{net}" (pins ' + " ".join(members) + "))")
    emitted = set()
    used_classes: dict[str, float] = {}
    capped: dict[str, float] = {}
    for cname, c in rules["classes"].items():
        if cname == "Default":
            continue
        cw = float(c.get("track_width", 0.25))
        members = [n for n in sorted(routable) if rules["assign"].get(n) == cname]
        members += [o for o in sorted(obstacles) if obstacle_class.get(o) == cname]
        if not members:
            continue
        # nets whose pins admit less than the class width go to a derived class at their cap
        narrow = {n: round(net_cap[n], 3) for n in members if n in routable and n in net_cap and net_cap[n] < cw - 1e-6}
        wide = [n for n in members if n not in narrow]
        cv = f" (circuit (use_via {class_via.get(cname, via_name)}))"
        cclr = float(d.get("clearance", 0.2))   # the FLOOR: a class clearance in the DSN binds pads of that class too
        if wide:
            L.append(f'    (class {_ident(cname)} ' + " ".join(f'"{n}"' for n in wide)
                     + cv + f" (rule (width {u(cw)}) (clearance {u(cclr)})))")
            used_classes[_ident(cname)] = cclr
        by_w: dict[float, list[str]] = {}
        for n, w in narrow.items():
            by_w.setdefault(w, []).append(n)
        for w, ns in sorted(by_w.items()):
            dname = f"{_ident(cname)}_w{int(round(w * 1000))}"
            L.append(f'    (class {dname} ' + " ".join(f'"{n}"' for n in ns)
                     + cv + f" (rule (width {u(w)}) (clearance {u(cclr)})))")
            used_classes[dname] = cclr
            for n in ns:
                capped[n] = w
        emitted.update(members)
    if capped:
        print(f"pad-entry cap: {len(capped)} net(s) routed narrower than their class -- "
              + ", ".join(f"{n} {w:.2f}" for n, w in sorted(capped.items())[:8]) + (" ..." if len(capped) > 8 else ""))
    rest = [n for n in sorted(routable) + sorted(obstacles) if n not in emitted]
    if rest:
        L.append("    (class Default " + " ".join(f'"{n}"' for n in rest)
                 + f" (rule (width {u(float(d.get('track_width', 0.25)))}) (clearance {u(float(d.get('clearance', 0.2)))})))")
        used_classes["Default"] = float(d.get("clearance", 0.2))
    # Cross-class pairs clear at the BOARD FLOOR. A DSN class clearance binds that class's PADS
    # as well as its wires, and a pair rule at max() then walls in every signal pin that sits
    # 0.25 mm from a 0.4 mm-class power pin (n600 U1: 20 % of nets unrouted, 392 "violations").
    # KiCad's own model (netrules_k, E9) is the same: project classes at the floor, the wide
    # clearance only on that class's copper via the .kicad_dru. The class's OWN rule above still
    # holds its wires apart from its own pads, and KiCad DRC judges the rest after import.
    # (The 555 case this replaced -- a `sig` trace 0.152 mm from a `plane` pad -- is covered
    # because the floor here is the board's track/pad clearance, not a class's smaller value.)
    names = sorted(used_classes)
    # the floor is the BOARD minimum (the project Default class, which netrules_k keeps at the
    # drc_matrix track clearance), never a class's smaller own value: the 555's `sig` class says
    # 0.152 and KiCad still wants 0.2 to a plane pad
    floor = max(float(d.get("clearance", 0.2)), min(used_classes.values()) if used_classes else 0.0)
    for i1, a1 in enumerate(names):
        for a2 in names[i1 + 1:]:
            L.append(f"    (class_class (classes {a1} {a2}) (rule (clearance {u(floor)})))")
    L.append("  )")
    # existing copper as protected wiring
    wires = []
    for s in pcb.segments():
        ref = kd._net_ref(kd.first(s, "net"))
        net = ref[1] if ref else ""
        if net not in routable and net not in ignore:
            continue
        a = kd.atoms(kd.first(s, "start")); b = kd.atoms(kd.first(s, "end"))
        w = float(kd.atoms(kd.first(s, "width"))[0]); lay = kd.first(s, "layer")[1]
        wires.append(f'    (wire (path {lay} {u(w)} {u(float(a[0]))} {uy(float(a[1]))} {u(float(b[0]))} {uy(float(b[1]))}) (net "{net}") (type protect))')
    fvias = 0
    for v in pcb.vias():
        ref = kd._net_ref(kd.first(v, "net"))
        net = ref[1] if ref else ""
        if net not in routable and net not in ignore:
            continue
        a = kd.atoms(kd.first(v, "at"))
        vu = kd.first(v, "uuid")
        vsz = kd.first(v, "size")
        if vu is not None and str(kd.atoms(vu)[0]) == _via_uuid("powerpoly", float(a[0]), float(a[1])):
            # a power via array sits inside its own pour/pad. As a same-net via Freerouting counts every
            # one as a hole-clearance violation (run 8: 86) and stalls; left out entirely it routes over
            # them (run 9: 78 hard errors). So: a KEEPOUT disc the via's size plus the clearance.
            continue
        vnm = f"V{int(round(float(vsz[1]) * 1000))}" if vsz is not None else via_name
        if vnm not in via_sets:
            via_sets[vnm] = (float(vsz[1]), float((kd.first(v, "drill") or [0, via_drill])[1]))
        wires.append(f'    (via {vnm} {u(float(a[0]))} {uy(float(a[1]))} (net "{net}") (type protect))')
        fvias += 1
    wires = zone_wires + wires
    if wires:
        L += ["  (wiring", *wires, "  )"]
    L.append(")")
    meta = {"board": board, "unit": "um", "resolution": 1, "y_negated": True, "layers": layers,
            "via": {"size": via_size, "drill": via_drill, "name": via_name},
            "vias": {nm: {"size": vd, "drill": vh} for nm, (vd, vh) in via_sets.items()},
            "routable_nets": sorted(routable), "ignored_nets": sorted(ignore), "plane_nets": sorted(planes),
            "single_pin_nets": single, "keepouts": len(keepouts), "zone_planes": zone_planes,
            "protected_wires": len(wires) - fvias, "protected_vias": fvias}
    return "\n".join(L) + "\n", meta


def _rot_bbox(w: float, h: float, rot_deg: float) -> tuple[float, float]:
    r = math.radians(rot_deg)
    c, s = abs(math.cos(r)), abs(math.sin(r))
    return (round(w * c + h * s, 3), round(w * s + h * c, 3))


def _ident(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in name)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("-o", "--out")
    ap.add_argument("--planes", help="comma list of nets modelled as planes (default: netclasses.json plane.nets, else GND)")
    ap.add_argument("--route-planes", action="store_true", help="route the plane nets as traces too")
    ap.add_argument("--max-width", type=float, help="cap every class routing width (mm); the polygon supplies the copper")
    ap.add_argument("--ignore", default="", help="comma list of nets to keep off the router (obstacles + protected copper)")
    ap.add_argument("--ignore-classes", default="", help="comma list of KiCad net classes to keep off the router")
    a = ap.parse_args()
    nc_p = kicadlib.board_dir(a.board) / "netclasses.json"
    nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p.exists() else {}
    planes = set(a.planes.split(",")) if a.planes else set((nc.get("plane") or {}).get("nets") or ["GND"])
    ignore = {n for n in a.ignore.split(",") if n}
    # hand_route_first nets stay off the router ONLY when the caller gave no --ignore list of its
    # own (2026-09-17): autolayout_k names exactly which nets each pass may route and expects
    # its "critical" and "power (polygon)" passes to route them locked -- with this line
    # unconditional, those two passes had ZERO routable nets on three comms runs ("0 unrouted",
    # nothing imported) and +5V/+4V0/XIN/XOUT/GSM_ANT/VREG_LX all stayed open.
    if not a.ignore:
        ignore |= set(((nc.get("hand_route_first") or {}).get("nets") or {}).keys())
    ignore |= set(((nc.get("autorouter") or {}).get("ignore_extra") or []))
    # plan names -> KiCad names ("/TIM")
    present = kb.net_names(kicadlib.board_dir(a.board) / f"{a.board}.kicad_pcb")
    planes, ignore = kb.map_names(planes, present), kb.map_names(ignore, present)
    text, meta = build(a.board, planes, ignore, {c for c in a.ignore_classes.split(",") if c}, a.route_planes, a.max_width)
    out = Path(a.out) if a.out else ROOT / ".tmp" / f"{a.board}.dsn"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    out.with_suffix(".dsn.meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    print(f"{len(meta['routable_nets'])} routable net(s): {', '.join(meta['routable_nets'])}")
    print(f"planes {meta['plane_nets']}, ignored {meta['ignored_nets']}, single-pin {meta['single_pin_nets']}, "
          f"{meta['keepouts']} NPTH keepout(s), {meta['protected_wires']} protected wire(s), {meta['protected_vias']} via(s)")
    print(f"layers {meta['layers']}, via {meta['via']['size']}/{meta['via']['drill']} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
