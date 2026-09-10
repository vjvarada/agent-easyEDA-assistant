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

def copper_layers(pcb: kd.Pcb) -> list[str]:
    names = [n for _i, n, t in pcb.layers() if n.endswith(".Cu") and t in ("signal", "mixed", "power", "jumper")]
    inner = sorted((n for n in names if n.startswith("In")), key=lambda s: int("".join(ch for ch in s if ch.isdigit()) or 0))
    return (["F.Cu"] if "F.Cu" in names else []) + inner + (["B.Cu"] if "B.Cu" in names else [])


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
    assign = {n: v[0] for n, v in (ns.get("netclass_assignments") or {}).items() if v}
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

def build(board: str, planes: set[str], ignore: set[str], ignore_classes: set[str], route_planes: bool) -> tuple[str, dict]:
    pcb = kd.Pcb(kicadlib.board_dir(board) / f"{board}.kicad_pcb")
    layers = copper_layers(pcb)
    if not layers:
        sys.exit("board has no copper layers")
    rules = project_rules(board, pcb)
    for c in ignore_classes:
        ignore |= {n for n, cl in rules["assign"].items() if cl == c}
    if route_planes:
        planes = set()
    outline = chain(outline_segments(pcb))

    padstacks: dict[tuple, str] = {}
    pins, keepouts = [], []
    nets: dict[str, list[str]] = {}
    obstacles: dict[str, list[str]] = {}
    obstacle_class: dict[str, str] = {}  # an obstacle pad keeps its real net's class, so its clearance holds
    i = 0
    for fp in pcb.footprints():
        info = kp.footprint_info(fp)
        for p in kp.footprint_pads_world(fp):
            i += 1
            net = p["net"][1] if p["net"] else ""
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
    via_size, via_drill = rules["via"]
    via_name = f"V{int(round(via_size * 1000))}"
    L = ['(pcb "kicad-oracle"',
         '  (parser (string_quote ") (space_in_quoted_tokens on) (host_cad KiCad-files-first))',
         "  (resolution um 1)", "  (unit um)", "  (structure"]  # values ARE um: with `um 10` Freerouting read 250 as 0.0625 mm
    for name in layers:
        L.append(f"    (layer {name} (type signal))")
    L.append("    (boundary (path pcb 0 " + " ".join(f"{u(x)} {uy(y)}" for x, y in outline) + "))")
    for x, y, r in keepouts:
        for lay in layers:
            L.append(f'    (keepout "npth" (circle {lay} {u(2 * r)} {u(x)} {uy(y)}))')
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
    L.append(f"    (padstack {via_name}")
    for lay in layers:
        L.append(f"      (shape (circle {lay} {u(via_size)}))")
    L += ["      (attach off))", "  )", "  (network"]
    for net, members in sorted(routable.items()) + sorted(obstacles.items()):
        L.append(f'    (net "{net}" (pins ' + " ".join(members) + "))")
    emitted = set()
    used_classes: dict[str, float] = {}
    for cname, c in rules["classes"].items():
        if cname == "Default":
            continue
        members = [n for n in sorted(routable) if rules["assign"].get(n) == cname]
        members += [o for o in sorted(obstacles) if obstacle_class.get(o) == cname]
        if not members:
            continue
        L.append(f'    (class {_ident(cname)} ' + " ".join(f'"{n}"' for n in members)
                 + f" (rule (width {u(float(c.get('track_width', 0.25)))}) (clearance {u(float(c.get('clearance', 0.2)))})))")
        emitted.update(members)
        used_classes[_ident(cname)] = float(c.get("clearance", 0.2))
    rest = [n for n in sorted(routable) + sorted(obstacles) if n not in emitted]
    if rest:
        L.append("    (class Default " + " ".join(f'"{n}"' for n in rest)
                 + f" (rule (width {u(float(d.get('track_width', 0.25)))}) (clearance {u(float(d.get('clearance', 0.2)))})))")
        used_classes["Default"] = float(d.get("clearance", 0.2))
    # KiCad clears two items at the LARGER of their classes' clearances; Freerouting uses the
    # routed net's own class unless told the pair rule. Without this a `sig` trace passed a
    # `plane` pad at 0.152 mm against KiCad's 0.2 (555 board, 2026-09-10).
    names = sorted(used_classes)
    for i1, a1 in enumerate(names):
        for a2 in names[i1 + 1:]:
            L.append(f"    (class_class (classes {a1} {a2}) (rule (clearance {u(max(used_classes[a1], used_classes[a2]))})))")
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
        wires.append(f'    (via {via_name} {u(float(a[0]))} {uy(float(a[1]))} (net "{net}") (type protect))')
        fvias += 1
    if wires:
        L += ["  (wiring", *wires, "  )"]
    L.append(")")
    meta = {"board": board, "unit": "um", "resolution": 1, "y_negated": True, "layers": layers,
            "via": {"size": via_size, "drill": via_drill, "name": via_name},
            "routable_nets": sorted(routable), "ignored_nets": sorted(ignore), "plane_nets": sorted(planes),
            "single_pin_nets": single, "keepouts": len(keepouts), "protected_wires": len(wires) - fvias, "protected_vias": fvias}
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
    ap.add_argument("--ignore", default="", help="comma list of nets to keep off the router (obstacles + protected copper)")
    ap.add_argument("--ignore-classes", default="", help="comma list of KiCad net classes to keep off the router")
    a = ap.parse_args()
    nc_p = kicadlib.board_dir(a.board) / "netclasses.json"
    nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p.exists() else {}
    planes = set(a.planes.split(",")) if a.planes else set((nc.get("plane") or {}).get("nets") or ["GND"])
    ignore = {n for n in a.ignore.split(",") if n}
    ignore |= set(((nc.get("hand_route_first") or {}).get("nets") or {}).keys())
    ignore |= set(((nc.get("autorouter") or {}).get("ignore_extra") or []))
    # plan names -> KiCad names ("/TIM")
    pcb = kd.Pcb(kicadlib.board_dir(a.board) / f"{a.board}.kicad_pcb")
    present = set()
    for node in kd.walk(pcb.root, "net"):
        ref = kd._net_ref(node)
        if ref and ref[1]:
            present.add(ref[1])
    fix = lambda s: {(n if n in present else ("/" + n if "/" + n in present else n)) for n in s}
    planes, ignore = fix(planes), fix(ignore)
    text, meta = build(a.board, planes, ignore, {c for c in a.ignore_classes.split(",") if c}, a.route_planes)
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
