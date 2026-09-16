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

NL = chr(10)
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
TURN_LEN_ALT = 2.0   # every other pin's turned segment is longer: DOG-BONE vias stagger in two rows
TIP_EXTRA = 0.35
VIA_REACH = (0.0, 0.4, 0.8, 1.2)   # how much further the via may sit past the stub end if the end is blocked
LOCAL_MM = 5.0       # a pin whose net has another pad this close is served on the TOP layer: it does
                     # not need the dog-bone, and on a 0.40 mm-pitch part the dog-bones are rationed


def _seg_dist(p, a, b) -> float:
    ax, ay = a; bx, by = b; px, py = p
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _seg_seg(a, b, c, d) -> float:
    return min(_seg_dist(a, c, d), _seg_dist(b, c, d), _seg_dist(c, a, b), _seg_dist(d, a, b))


def plan(board: str, pitch_max: float, with_vias: bool = False,
         staged: bool = False) -> tuple[list, list[str], list]:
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
    board_min_w = float((((pro.get("board") or {}).get("design_settings") or {}).get("rules") or {}).get("min_track_width") or 0.0)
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
    # WHICH pin gets the via, not how many. Two 0.6/0.3 vias need 0.752 mm of lateral room and a
    # 0.40 mm-pitch QFN offers 0.40, so a two-row stagger at 0.80 mm is the geometric ceiling --
    # about half the pins, and the half was being chosen by pin PARITY. On the RP2350 that gave 14
    # dog-bones to nets that end inside the block (QSPI to a flash 3 mm away, a rail to its own
    # decap, XIN to its crystal) while 10 pins whose nets cross the board got none (2026-09-15).
    # A pin whose net has another pad within LOCAL_MM can be served on the top layer; the rest
    # claim the escape room first.
    pads_by_net: dict[str, list[tuple[float, float]]] = {}
    for _i, _pads in fps:
        for q in _pads:
            n = q["net"][1] if q["net"] else ""
            if n:
                pads_by_net.setdefault(n, []).append((float(q["wx"]), float(q["wy"])))

    def travels(net: str, x: float, y: float) -> bool:
        """True if this pin has no partner pad close enough to reach without changing layer.

        REPORTED, not acted on. Claiming the via sites in need-order instead of pin order was
        tried on the RP2350 (2026-09-15) and moved the totals by exactly zero -- a side's exit
        pins are one contiguous run, so the pins competing for a site are travelling pins either
        way. It is printed per pin so a real imbalance on some other part is visible.
        """
        near = min((math.dist((x, y), q) for q in pads_by_net.get(net, []) if math.dist((x, y), q) > 1e-6),
                   default=1e9)
        return near > LOCAL_MM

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
    if staged:
        # A block STAGED outside the outline (step 2 / 3b-i of the reference-first placement) is
        # 100+ mm from the board, so the edge check refuses every stub and every via and the answer
        # says nothing about the block: on 2026-09-15 the RP2350 master read "0 pins fanned out, 51
        # refused" purely because it sat in the gallery, while the same block measured 29 of 51 with
        # the outline suspended. Every copper clearance is still the real one -- only the edge is
        # dropped, and NOTHING may be written in this mode.
        inside = lambda x, y: True

    vsz, vdr = (float(v) for v in ((nc.get("vias") or {}).get("signal") or (nc.get("vias") or {}).get("default") or "0.6/0.3mm")
                .replace("mm", "").split("/"))
    vr = vsz / 2.0
    c_via = float(m.get("hole_any", 0.3))
    vias = []   # (x, y, r, net) -- existing + planned
    for v in pcb.vias():
        at = kd.first(v, "at"); n = kd._net_ref(kd.first(v, "net"))
        vias.append((float(at[1]), float(at[2]), float(kd.first(v, "size")[1]) / 2.0, n[1] if n else ""))

    from viaclear_k import CopperIndex, pad_shape as _pad_shape
    from shapely.geometry import Point as _Point
    idx = CopperIndex(pcb, nc)
    if staged:
        idx.board = None
    stub_layer = "F.Cu"   # pads as their real shapes: the capsule model put a via 0.13 mm from an 0603 corner

    why: dict[str, str] = {}      # the last refusal's reason, for the per-pin report

    def via_clear(x, y, net) -> bool:
        if not inside(x, y):
            why["v"] = "outside the board outline"
            return False
        if not idx.via_ok(x, y, vsz, vdr, net):
            b = idx.via_blocker(x, y, vsz, vdr, net)
            why["v"] = f"{b[1]} at {b[0]:.3f} mm (needs {b[2]:.2f})" if b else "clearance"
            return False
        for c, d, hw2, sn in segs:   # the stubs planned in this run (not on the index yet)
            if sn != net and _seg_dist((x, y), c, d) < vr + hw2 + clr:
                why["v"] = f"this run's own {sn} stub at {_seg_dist((x, y), c, d):.3f} mm"
                return False
        return True

    def clear(a, b, hw, net) -> bool:
        if not (inside(*a) and inside(*b)):
            why["s"] = "outside the board outline"
            return False
        # the real pad shapes (rectangles): the capsule model let a turned stub sit 0.153 mm from
        # the neighbouring pin's corner, and Freerouting then refused every net near it (run 7: 88
        # "holeClearance" violations, all fan-out stubs vs pins)
        if not idx.seg_ok(a, b, 2 * hw, net, stub_layer):
            bl = idx.seg_blocker(a, b, 2 * hw, net, stub_layer)
            why["s"] = f"{bl[1]} at {bl[0]:.3f} mm (needs {bl[2]:.2f})" if bl else "clearance"
            return False
        for c, d, hw2, sn in segs:
            if sn != net and _seg_seg(a, b, c, d) < hw + hw2 + clr:
                why["s"] = f"this run's own {sn} stub at {_seg_seg(a, b, c, d):.3f} mm"
                return False
        for vx, vy, r2, vn in vias:
            if vn != net and _seg_dist((vx, vy), a, b) < hw + r2 + clr:
                why["s"] = f"this run's own {vn} via at {_seg_dist((vx, vy), a, b):.3f} mm"
                return False
        return True

    from coppergen_k import via_node
    layers = kb.copper_layers(pcb)
    nodes, report, detail = [], [], []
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
        made = refused = with_via = 0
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
                # never below the BOARD minimum (2026-09-17): a 0.18 mm stub on a 0.20 mm QFN pad was 91
                # track_width errors against the 8 mil floor; 0.2032 on a 0.20 pad is 1.6 um wider than
                # the pad and still 0.198 mm from the next pad, which the 0.152 floor clearance accepts
                width = max(width, 0.1, board_min_w)
                hw = width / 2.0
                x0, y0 = float(q["wx"]), float(q["wy"])
                e1 = (x0 + nx * (long_ / 2 + TIP_EXTRA), y0 + ny * (long_ / 2 + TIP_EXTRA))
                if not clear((x0, y0), e1, hw, net):
                    refused += 1
                    detail.append((info["ref"], q["number"], net,
                                   side + ("*" if travels(net, x0, y0) else ""),
                                   "NO STUB", why.get("s", "?")))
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
                turn_len = (TURN_LEN_ALT if (with_vias and i % 2) else TURN_LEN)
                turned = None
                for th in (theta, theta / 2.0, 0.0):
                    dxu, dyu = nx * math.cos(th) + tx * math.sin(th), ny * math.cos(th) + ty * math.sin(th)
                    e2 = (e1[0] + dxu * turn_len, e1[1] + dyu * turn_len)
                    if clear(e1, e2, hw, net):
                        out.append((e1, e2))
                        turned = (dxu, dyu)
                        break
                via_at = None
                if with_vias:
                    # DOG-BONE: the via at the stub's end (or a little further along it) -- the QFN
                    # escape is then SOLVED before any router runs; the router starts from a 0.6 mm
                    # via in open board, never from a 0.28 mm pin between two others
                    end = out[-1][1]
                    dxu, dyu = turned if turned else (nx, ny)
                    why.pop("v", None)
                    # the via's COPPER keeps the track clearance from its OWN pad too (2026-09-17):
                    # Freerouting counts a same-net via 0.05 mm off its pad's end as a hole-clearance
                    # violation (run 2: 40 of them round the RP2350) and then routes nothing near it,
                    # which is how +3V3 ended with 18 open items. KiCad does not mind; the router does.
                    _own = _pad_shape(q)
                    for extra in VIA_REACH:
                        vx, vy = end[0] + dxu * extra, end[1] + dyu * extra
                        if _own.distance(_Point(vx, vy)) < vr + clr - 1e-6:
                            why["v"] = f"own pad at {_own.distance(_Point(vx, vy)):.3f} mm (needs {vr + clr:.2f})"
                            continue
                        if via_clear(vx, vy, net) and (extra == 0.0 or clear(end, (vx, vy), hw, net)):
                            via_at = (round(vx, 3), round(vy, 3))
                            if extra > 0.0:
                                out.append((end, (vx, vy)))
                            break
                for a, b in out:
                    uid = kb.auto_uuid("fanout", net, round(a[0], 4), round(a[1], 4), round(b[0], 4), round(b[1], 4))
                    lay = "B.Cu" if any(str(l) == "B.Cu" for l in q["layers"]) and not any(str(l) == "F.Cu" for l in q["layers"]) else "F.Cu"
                    nodes.append(S("segment", S("start", round(a[0], 4), round(a[1], 4)), S("end", round(b[0], 4), round(b[1], 4)),
                                   S("width", width), S("locked", Sym("yes")), S("layer", lay), S("net", net), S("uuid", uid)))
                    segs.append((a, b, hw, net))
                detail.append((info["ref"], q["number"], net, side + ("*" if travels(net, x0, y0) else ""),
                               "ok" if (via_at or not with_vias) else "NO VIA",
                               f"via +{math.dist(via_at, out[-1][1]):.1f} mm" if via_at
                               else (why.get("v", "-") if with_vias else "stub only")))
                if via_at:
                    nodes.append(via_node(net, via_at[0], via_at[1], vsz, vdr, layers, plan_name="fanout"))
                    vias.append((via_at[0], via_at[1], vr, net))
                    idx.add_via(via_at[0], via_at[1], vsz, vdr, net)
                    with_via += 1
                made += 1
        report.append(f"{info['ref']:5} {info['lib_id'].split(':')[-1][:34]:34} pitch {pitch:.2f} mm  {made} pin(s) fanned out"
                      + (f", {with_via} with a dog-bone via" if with_vias else "")
                      + (f", {refused} refused (no clear straight stub)" if refused else ""))
    return nodes, report, detail


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--pitch", type=float, default=0.65, help="parts at or below this pad pitch get a fan-out (mm)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--detail", metavar="REF",
                    help="print every pin of this part: stub, dog-bone via, and what refuses it")
    ap.add_argument("--staged", action="store_true",
                    help="the part is staged OUTSIDE the outline: measure its escape with the edge "
                         "check suspended (measurement only -- refuses --apply)")
    ap.add_argument("--via", action="store_true", help="dog-bone: a via at every stub end (staggered), so the escape is solved before routing")
    a = ap.parse_args()
    p = kb.paths(a.board)
    if a.staged and a.apply:
        sys.exit("--staged is a measurement of a block outside the outline; it cannot be applied")
    nodes, report, detail = plan(a.board, a.pitch, with_vias=a.via, staged=a.staged)
    for line in report:
        print("  " + line)
    if a.detail:
        rows = [r for r in detail if r[0] == a.detail]
        bad = [r for r in rows if r[4] != "ok"]
        print(f"{NL}  {a.detail}: {len(rows)} netted pin(s), {len(rows) - len(bad)} escape to another layer, {len(bad)} do not")
        for ref, pin, net, side, verdict, whys in bad:
            print(f"    {side} pin {pin:<3} {net:<18} {verdict:<8} {whys}")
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
