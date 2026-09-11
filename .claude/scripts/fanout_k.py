#!/usr/bin/env python3
"""fanout_k.py -- deterministic ESCAPE stubs for fine-pitch parts, locked, before any router runs.

    python fanout_k.py --board <b>              # dry run: which parts, how many stubs, any refused
    python fanout_k.py --board <b> --apply      # write the stubs (locked, pipeline uuids)

Why: Freerouting escapes a 0.5 mm-pitch QFN in whatever order it reaches the nets, and the first
traces to leave a side bend across the lanes of the pins between them; on n600 U1 pins 24 and 25
(the middle of a side) stayed unrouted with an empty board around them while 22/23/26/27 routed,
and its own `--fanout` mode changed nothing. A hand layout fans the side out first. This does that:
for every part with >= 8 SMD pads at a pitch <= --pitch (0.65 mm), every netted pin gets
  1. a straight stub along the pin's axis, from the pad centre to just past its tip (+0.35 mm), and
  2. a second segment turned AWAY from the side's centre by 18 deg per pin of distance from it
     (capped at 45 deg), 1.2 mm long -- so the stub ends spread from 0.5 mm apart at the pins to
     ~0.8-1.0 mm apart, room for the router to turn each one and drop a via.
Width = the pad's short side capped at the net's class width (0.25 mm into a 0.28 mm pin: the
edge clears the neighbouring pin by the board floor). Each segment is checked against every
foreign pad, every earlier stub and the outline inset; a turned segment that would collide is
tried at half the angle, then dropped (the straight stub stays). Pins on plane nets (GND) and
no-connect pins get nothing -- `gndvias_k` gives plane pins their via; exposed pads are skipped.
Segments are LOCKED and carry `kicadboard.auto_uuid("fanout", ...)`, so `ripup_k --auto-locked`
removes them before a re-place while a human's lock survives; dsngen_k exports them as
protected wiring, so Freerouting continues from the stub ends.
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
from kicaddoc import S, Sym  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

STEP_DEG = 18.0
MAX_DEG = 45.0
TURN_LEN = 1.2
TIP_EXTRA = 0.35


def _seg_dist(p, a, b) -> float:
    ax, ay = a; bx, by = b; px, py = p
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _seg_seg(a, b, c, d) -> float:
    return min(_seg_dist(a, c, d), _seg_dist(b, c, d), _seg_dist(c, a, b), _seg_dist(d, a, b))


def plan(board: str, pitch_max: float) -> tuple[list, list[str]]:
    p = kb.paths(board)
    nc = json.loads(p["netclasses"].read_text(encoding="utf-8")) if p["netclasses"].exists() else {}
    m = nc.get("drc_matrix_mm") or {}
    clr = float(m.get("track_pad", m.get("track_track", 0.2)))
    edge = float(m.get("outline", 0.5))
    pcb = kd.Pcb(p["pcb"])
    board_nets = kb.net_names(pcb)
    planes = {kb.match_net(n, board_nets) or n for n in ((nc.get("plane") or {}).get("nets") or [])}
    assign = kb.netclass_assignments(p["pro"])
    pro = kb.load_pro(p["pro"])
    class_w = {c["name"]: float(c.get("track_width", 0.25)) for c in (pro.get("net_settings") or {}).get("classes", [])}
    default_w = class_w.get("Default", 0.25)
    # every pad on the board (foreign-pad clearance) + existing copper
    allpads = []
    fps = []
    for fp in pcb.footprints():
        info = kp.footprint_info(fp)
        pads = kp.footprint_pads_world(fp)
        fps.append((info, pads))
        for q in pads:
            # a pad as a CAPSULE (its long axis as a core segment, radius = half the short side):
            # a disc of the long half-dimension would put every 0.5 mm-pitch neighbour "in
            # collision" and refuse every stub (first run: 21/21 refused)
            w, h = float(q["w"]), float(q["h"])
            ang = math.radians(float(q.get("abs_rot") or q.get("rot") or 0.0))
            ux, uy = (math.cos(ang), math.sin(ang)) if w >= h else (-math.sin(ang), math.cos(ang))
            half = (max(w, h) - min(w, h)) / 2.0
            x, y = float(q["wx"]), float(q["wy"])
            allpads.append(((x - ux * half, y - uy * half), (x + ux * half, y + uy * half), min(w, h) / 2.0, q["net"][1] if q["net"] else ""))
    segs = []
    for s in pcb.segments():
        a, b = kd.first(s, "start"), kd.first(s, "end"); n = kd._net_ref(kd.first(s, "net"))
        segs.append(((float(a[1]), float(a[2])), (float(b[1]), float(b[2])), float(kd.first(s, "width")[1]) / 2.0, n[1] if n else ""))
    from dsngen_k import outline_segments, chain
    try:
        from shapely.geometry import Polygon, Point
        inset = Polygon(chain(outline_segments(pcb))).buffer(-edge)
        inside = lambda x, y: inset.contains(Point(x, y))
    except Exception:  # noqa: BLE001
        inside = lambda x, y: True

    def clear(a, b, hw, net) -> bool:
        if not (inside(*a) and inside(*b)):
            return False
        for pa, pb, hm, pn in allpads:
            if pn != net and _seg_seg(a, b, pa, pb) < hw + hm + clr:
                return False
        for c, d, hw2, sn in segs:
            if sn != net and _seg_seg(a, b, c, d) < hw + hw2 + clr:
                return False
        return True

    nodes, report = [], []
    for info, pads in fps:
        smd = [q for q in pads if q["kind"] == "smd" and max(float(q["w"]), float(q["h"])) < 1.5]
        if len(smd) < 8:
            continue
        pts = [(float(q["wx"]), float(q["wy"])) for q in smd]
        pitch = min(math.dist(pts[i], pts[j]) for i in range(len(pts)) for j in range(i + 1, len(pts)))
        if pitch > pitch_max:
            continue
        cx, cy = float(info["x"]), float(info["y"])
        sides: dict[str, list] = {}
        for q in smd:
            dx, dy = float(q["wx"]) - cx, float(q["wy"]) - cy
            if abs(dx) >= abs(dy):
                side, normal, along = ("E" if dx > 0 else "W"), (1.0 if dx > 0 else -1.0, 0.0), dy
            else:
                side, normal, along = ("S" if dy > 0 else "N"), (0.0, 1.0 if dy > 0 else -1.0), dx
            sides.setdefault(side, []).append((along, q, normal))
        made = refused = 0
        for side, items in sides.items():
            items.sort(key=lambda t: t[0])
            n = len(items)
            for i, (along, q, (nx, ny)) in enumerate(items):
                net = q["net"][1] if q["net"] else ""
                if not net or net.startswith("unconnected-") or net in planes:
                    continue
                k = i - (n - 1) / 2.0
                w, h = float(q["w"]), float(q["h"])
                short, long_ = min(w, h), max(w, h)
                width = round(min(short - 0.02, class_w.get(assign.get(net, "Default"), default_w)), 3)
                width = max(width, 0.1)
                hw = width / 2.0
                x0, y0 = float(q["wx"]), float(q["wy"])
                e1 = (x0 + nx * (long_ / 2 + TIP_EXTRA), y0 + ny * (long_ / 2 + TIP_EXTRA))
                if not clear((x0, y0), e1, hw, net):
                    refused += 1
                    continue
                out = [((x0, y0), e1)]
                # tangent pointing toward increasing `along` (away from the side centre for k > 0)
                tx, ty = (-ny, nx)
                if (tx * (1.0 if abs(nx) < 0.5 else 0.0) + ty * (0.0 if abs(nx) < 0.5 else 1.0)) < 0:
                    tx, ty = -tx, -ty
                # along axis: for E/W sides along = dy (tangent must have +y); for N/S along = dx (+x)
                if abs(nx) > 0.5:
                    tx, ty = 0.0, 1.0
                else:
                    tx, ty = 1.0, 0.0
                theta = math.radians(max(-MAX_DEG, min(MAX_DEG, STEP_DEG * k)))
                for th in (theta, theta / 2.0):
                    if abs(th) < 1e-9:
                        break
                    dxu, dyu = nx * math.cos(th) + tx * math.sin(th), ny * math.cos(th) + ty * math.sin(th)
                    e2 = (e1[0] + dxu * TURN_LEN, e1[1] + dyu * TURN_LEN)
                    if clear(e1, e2, hw, net):
                        out.append((e1, e2))
                        break
                for a, b in out:
                    uid = kb.auto_uuid("fanout", net, round(a[0], 4), round(a[1], 4), round(b[0], 4), round(b[1], 4))
                    lay = "B.Cu" if any(str(l) == "B.Cu" for l in q["layers"]) and not any(str(l) == "F.Cu" for l in q["layers"]) else "F.Cu"
                    nodes.append(S("segment", S("start", round(a[0], 4), round(a[1], 4)), S("end", round(b[0], 4), round(b[1], 4)),
                                   S("width", width), S("locked", Sym("yes")), S("layer", lay), S("net", net), S("uuid", uid)))
                    segs.append((a, b, hw, net))
                made += 1
        report.append(f"{info['ref']:5} {info['lib_id'].split(':')[-1][:34]:34} pitch {pitch:.2f} mm  {made} pin(s) fanned out"
                      + (f", {refused} refused (no clear straight stub)" if refused else ""))
    return nodes, report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--pitch", type=float, default=0.65, help="parts at or below this pad pitch get a fan-out (mm)")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    p = kb.paths(a.board)
    nodes, report = plan(a.board, a.pitch)
    for line in report:
        print("  " + line)
    print(f"{len(nodes)} stub segment(s) {'written' if a.apply else 'would be written'}")
    if a.apply and nodes:
        pcb = kd.Pcb(p["pcb"])
        i = kb.insert_at(pcb.root, before=kb.BEFORE_ZONES)
        pcb.root[i:i] = nodes
        pcb.save(p["pcb"])
        from kicadcli import KicadCli
        rep = KicadCli().drc(p["pcb"])
        hard = kb.drc_hard(rep)
        print(f"DRC after fan-out: {len(hard)} hard error(s), {len(rep.unconnected)} unconnected")
        for v in hard[:6]:
            print("   ", v.type, v.description[:90])
        return 1 if hard else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
