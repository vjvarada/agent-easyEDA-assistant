#!/usr/bin/env python3
"""gndvias_k.py -- give every plane-net SMD pad the fill could not reach its own via, so it joins
the inner planes: the "decap ground via" every hand layout has, generated from KiCad's verdict.

    python gndvias_k.py --board <b>            # dry run: which pads, where the via would go
    python gndvias_k.py --board <b> --apply    # write vias, refill zones, re-check

Why: an outer-layer plane pour cannot reach a GND pad that sits inside a higher-priority power
polygon or behind a wall of foreign copper (n600, 2026-09-11: 9 GND pads unconnected and 7
starved thermal reliefs after the automatic pour). A through-hole pad reaches the inner planes
by itself; an SMD pad needs a via. The pads come from `kicad-cli pcb drc` (unconnected_items +
starved_thermal naming a `[<plane net>]` SMD pad); the via goes outboard of the pad (away from
the footprint centre; the other seven directions are tried after), at the first spot that clears
every foreign pad, track and via by the board's DRC matrix and stays inside the outline. Vias
carry coppergen's deterministic uuid (plan "gndvias"), so `coppergen_k --clear gndvias` removes
them. A pad with no room for a touching via (a QFN pin) gets a via up to 2 mm out on a short
stub trace on its own layer, clearance-checked the same way. Two rounds: a refill can reveal a pad the first round's via now serves.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402
import kicadpcb as kp  # noqa: E402
from kicadcli import KicadCli  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PAD_RE = re.compile(r"^Pad (\S+) \[([^\]]+)\] of (\S+) on ([FB])\.Cu")


def needy_pads(rep, planes: set[str]) -> set[tuple[str, str]]:
    out = set()
    for v in list(rep.unconnected) + [v for v in rep.violations if v.type == "starved_thermal"]:
        for it in v.items:
            m = PAD_RE.match(it.description or "")
            if m and m.group(2) in planes:
                out.add((m.group(3), m.group(1)))
    return out


def _seg_dist(p, a, b) -> float:
    ax, ay = a; bx, by = b; px, py = p
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def plan_vias(board: str, rep, apply: bool, all_pads: bool = False) -> tuple[list, list[str]]:
    p = kb.paths(board)
    nc = json.loads(p["netclasses"].read_text(encoding="utf-8"))
    m = nc.get("drc_matrix_mm") or {}
    c_pad, c_trk, c_via = float(m.get("via_pad", 0.2)), float(m.get("track_track", 0.2)), float(m.get("hole_any", 0.3))
    edge = float(m.get("outline", 0.5))
    size, drill = (float(v) for v in ((nc.get("vias") or {}).get("default") or "0.6/0.3mm").replace("mm", "").split("/"))
    vr = size / 2.0
    pcb = kd.Pcb(p["pcb"])
    board_nets = kb.net_names(pcb)
    planes = {kb.match_net(n, board_nets) or n for n in ((nc.get("plane") or {}).get("nets") or [])}
    want = needy_pads(rep, planes)
    # geometry
    pads = []   # (x, y, halfmax, net, ref, num, kind)
    fp_at = {}
    for fp in pcb.footprints():
        info = kp.footprint_info(fp)
        fp_at[info["ref"]] = (float(info["x"]), float(info["y"]))
        for q in kp.footprint_pads_world(fp):
            net = q["net"][1] if q["net"] else ""
            pl = [str(l) for l in q.get("layers") or []]
            pad_layer = "B.Cu" if any(l.startswith("B.") for l in pl) and not any(l.startswith("F.") or l == "*.Cu" for l in pl) else "F.Cu"
            w, h = float(q["w"]), float(q["h"])
            rot = math.radians(float(q.get("abs_rot") or q.get("rot") or 0.0))
            axis = None if abs(w - h) < 0.05 else (rot if w > h else rot + math.pi / 2)   # long-axis direction (KiCad y-down: angle sign is cosmetic here)
            pads.append((float(q["wx"]), float(q["wy"]), max(w, h) / 2.0, net, info["ref"], str(q["number"]), q["kind"], pad_layer, axis))
    segs = []
    for s in pcb.segments():
        a, b = kd.first(s, "start"), kd.first(s, "end")
        n = kd._net_ref(kd.first(s, "net"))
        segs.append(((float(a[1]), float(a[2])), (float(b[1]), float(b[2])), float(kd.first(s, "width")[1]) / 2.0, n[1] if n else "",
                     str(kd.first(s, "layer")[1])))
    vias = []
    for v in pcb.vias():
        at = kd.first(v, "at"); n = kd._net_ref(kd.first(v, "net"))
        vias.append((float(at[1]), float(at[2]), float(kd.first(v, "size")[1]) / 2.0, n[1] if n else ""))
    from dsngen_k import outline_segments, chain
    try:
        from shapely.geometry import Polygon, Point
        inset = Polygon(chain(outline_segments(pcb))).buffer(-(edge + vr))
        inside = lambda x, y: inset.contains(Point(x, y))
    except Exception:  # noqa: BLE001
        inside = lambda x, y: True

    if all_pads:
        # --all: EVERY plane-net SMD pad gets its via unless one already touches it or a
        # plane-net track leaves it. When the outer layer carries no plane pour (F.Cu = power
        # polygons + parts, the plane on In1), each GND pad needs its own via, and kicad-cli's
        # unconnected pairs are too unreliable to enumerate them (pad-with-itself, cross-net).
        for q in pads:
            x0, y0, hm0, net0, ref0, num0, kind0, _l0, _ax0 = q
            if kind0 != "smd" or net0 not in planes:
                continue
            if any(vn == net0 and math.hypot(vx - x0, vy - y0) <= hm0 + r2 for vx, vy, r2, vn in vias):
                continue
            if any(sn == net0 and (math.hypot(a[0] - x0, a[1] - y0) <= hm0 or math.hypot(b[0] - x0, b[1] - y0) <= hm0)
                   for a, b, _hw, sn, _l in segs):
                continue
            want.add((ref0, num0))

    from viaclear_k import CopperIndex, pad_shape
    idx = CopperIndex(pcb, nc)   # one clearance oracle: real pad shapes, every layer's tracks, every hole
    pad_geom, pad_dims = {}, {}
    for fp in pcb.footprints():
        info = kp.footprint_info(fp)
        for q in kp.footprint_pads_world(fp):
            pad_geom[(info["ref"], str(q["number"]))] = pad_shape(q)
            pad_dims[(info["ref"], str(q["number"]))] = (float(q["w"]), float(q["h"]), float(q.get("abs_rot") or q.get("rot") or 0.0))
    stub_w = float((nc.get("min_trace_mil") or 8) * 0.0254)
    stub_w = max(stub_w, 0.2)
    hw = stub_w / 2.0

    def clear(x, y, net) -> bool:
        return idx.via_ok(x, y, size, drill, net)

    def stub_clear(x0, y0, x1, y1, net, pad_layer) -> bool:
        return idx.seg_ok((x0, y0), (x1, y1), stub_w, net, pad_layer)

    nodes, report = [], []
    from shapely.geometry import Point as _Pt
    from coppergen_k import via_node
    from kicaddoc import S
    layers = kb.copper_layers(pcb)
    for ref, num in sorted(want):
        pad = next((q for q in pads if q[4] == ref and q[5] == num), None)
        if pad is None or pad[6] != "smd":
            continue
        x, y, hm, net, pad_layer = pad[0], pad[1], pad[2], pad[3], pad[7]
        cx, cy = fp_at.get(ref, (x, y))
        pg = pad_geom[(ref, num)]
        placed_list: list[tuple[float, float]] = []
        stub = False
        if hm >= vr + 0.3:
            # a large pad (an exposed pad, a tab, a shunt end) takes its vias INSIDE: an ARRAY
            # sized by the pad -- one via in a 10 A return is a fuse; QFN datasheets ask for 3x3
            w0, h0, rot0 = pad_dims[(ref, num)]
            pitch = size + c_via + 0.1
            nx = max(1, min(3, int((w0 - size - 0.1) // pitch) + 1))
            ny = max(1, min(3, int((h0 - size - 0.1) // pitch) + 1))
            r0 = math.radians(rot0)
            cs, sn = math.cos(r0), math.sin(r0)
            for ai in range(nx):
                for bi in range(ny):
                    lx, ly = (ai - (nx - 1) / 2.0) * pitch, (bi - (ny - 1) / 2.0) * pitch
                    vx, vy = round(x + cs * lx + sn * ly, 3), round(y - sn * lx + cs * ly, 3)
                    if clear(vx, vy, net):
                        placed_list.append((vx, vy))
                        idx.add_via(vx, vy, size, drill, net)
        placed = placed_list[0] if placed_list else None
        # the pin's own long axis, pointing away from the footprint centre, is the escape direction
        axis = pad[8]
        if axis is None:
            ang0 = math.atan2(y - cy, x - cx) if (x, y) != (cx, cy) else 0.0
        else:
            ang0 = axis if math.cos(axis) * (x - cx) + math.sin(axis) * (y - cy) >= 0 else axis + math.pi
        # 1) a via OVERLAPPING the pad edge by >= 0.1 mm (connected, no trace); the old "touching"
        #    tier sat a clearance away and every such pad stayed unconnected (run 5: 6 GND pads);
        # 2) a via up to 2 mm out on a short stub
        for reach, dists in (((False, tuple(hm + vr - 0.15 - 0.1 * i for i in range(6))),
                              (True, tuple(hm + vr + 0.8 + 0.2 * i for i in range(7)))) if not placed else ()):
            for k in (0, 1, -1, 2, -2, 3, -3, 4):          # outward first, then around
                ang = ang0 + k * math.pi / 4
                for d in dists:
                    vx, vy = x + d * math.cos(ang), y + d * math.sin(ang)
                    if not reach and pg.distance(_Pt(vx, vy)) > vr - 0.1:
                        continue                            # not overlapping this pad's real shape
                    if not (inside(vx, vy) and clear(vx, vy, net)):
                        continue
                    if reach and not stub_clear(x, y, vx, vy, net, pad_layer):
                        continue
                    placed, stub = (round(vx, 3), round(vy, 3)), reach
                    break
                if placed:
                    break
            if placed:
                break
        if placed:
            if stub:
                nodes.append(S("segment", S("start", round(x, 3), round(y, 3)), S("end", placed[0], placed[1]), S("width", stub_w),
                               S("layer", pad_layer), S("net", net), S("uuid", kb.auto_uuid("gndvias-stub", net, placed[0], placed[1]))))
                segs.append(((x, y), placed, hw, net, pad_layer))
                idx.add_segment((x, y), placed, stub_w, net, pad_layer)
            for pv in (placed_list or [placed]):
                nodes.append(via_node(net, pv[0], pv[1], size, drill, layers, plan_name="gndvias"))
                vias.append((pv[0], pv[1], vr, net))
            if not placed_list:
                idx.add_via(placed[0], placed[1], size, drill, net)
            report.append(f"{ref}.{num} [{net}] -> " + (f"{len(placed_list)} vias inside the pad" if placed_list else
                          f"via at ({placed[0]:.2f}, {placed[1]:.2f}){' via a stub' if stub else ''}"))
        else:
            report.append(f"{ref}.{num} [{net}] -> NO clear spot within 2 mm")
    if apply and nodes:
        i = kb.insert_at(pcb.root, before=kb.BEFORE_ZONES)
        pcb.root[i:i] = nodes
        pcb.save(p["pcb"])
    return nodes, report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--all", action="store_true", help="a via for EVERY plane-net SMD pad that has none (outer layer without a plane pour)")
    a = ap.parse_args()
    p = kb.paths(a.board)
    k = KicadCli()
    total = 0
    for rnd in range(a.rounds if a.apply else 1):
        rep = k.drc(p["pcb"])
        nodes, report = plan_vias(a.board, rep, a.apply, all_pads=a.all)
        for line in report:
            print("  " + line)
        print(f"round {rnd + 1}: {len(nodes)} via(s) {'written' if a.apply else 'would be written'}")
        total += len(nodes)
        if not nodes:
            break
        if a.apply:
            k.refill_zones(p["pcb"])
    if a.apply:
        rep = k.drc(p["pcb"])
        print(f"after: {len(rep.unconnected)} unconnected, {len(kb.drc_hard(rep))} hard error(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
