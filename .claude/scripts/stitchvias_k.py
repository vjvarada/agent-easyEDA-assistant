#!/usr/bin/env python3
"""stitchvias_k.py -- ground-stitching vias + the orphan-island audit on a `.kicad_pcb`: the
UNCHANGED `stitchvias` recipe (lambda/20 grid inside the pour INTERSECTION, clearance-rejected,
2 mm from existing same-net vias, then re-pour and re-audit) fed from the KiCad board instead of
the preview server's /api/raw.

    python stitchvias_k.py --board <b>                 # dry run + island audit (needs filled zones)
    python stitchvias_k.py --board <b> --apply         # write vias, refill, audit again
    python stitchvias_k.py --board <b> --audit-only
    python stitchvias_k.py --board <b> --pitch 4.5 --layers TOP,INNER_1,INNER_2,BOTTOM

The raw feed is built here from the file: zone `filled_polygon` rings per layer (so RUN
`coppergen_k --refill` first -- an unfilled zone has no copper to stitch), segments, vias, pads
(world pose from contract E2b), Edge.Cuts. Layer names follow stitchvias: TOP / INNER_n /
BOTTOM. Sequencing is the whole point: stitch AFTER the final route, or the copper it was
placed against moves.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
import kicadpcb as kp  # noqa: E402
from dsngen_k import outline_segments  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from kicadboard import LAYER_ALIAS, copper_layers  # noqa: E402


def kicad_raw(pcb_path: Path) -> dict:
    pcb = kd.Pcb(pcb_path)
    polygons = []
    for z in pcb.zones():
        net = kd._net_ref(kd.first(z, "net"))
        netname = net[1] if net else ""
        for fpz in kd.all_(z, "filled_polygon"):
            lay = kd.first(fpz, "layer")
            pts = kd.first(fpz, "pts")
            if lay is None or pts is None:
                continue
            flat = []
            for xy in kd.all_(pts, "xy"):
                a = kd.atoms(xy)
                flat += [float(a[0]), float(a[1])]
            if len(flat) >= 6:
                polygons.append({"net": netname, "layer": LAYER_ALIAS.get(lay[1], lay[1]), "sources": [flat]})
    tracks = []
    for s in pcb.segments():
        net = kd._net_ref(kd.first(s, "net"))
        a = kd.atoms(kd.first(s, "start")); b = kd.atoms(kd.first(s, "end"))
        tracks.append({"net": net[1] if net else "", "layer": LAYER_ALIAS.get(kd.first(s, "layer")[1], ""),
                       "x1": float(a[0]), "y1": float(a[1]), "x2": float(b[0]), "y2": float(b[1]),
                       "width": float(kd.atoms(kd.first(s, "width"))[0])})
    vias = []
    for v in pcb.vias():
        net = kd._net_ref(kd.first(v, "net"))
        a = kd.atoms(kd.first(v, "at"))
        vias.append({"net": net[1] if net else "", "x": float(a[0]), "y": float(a[1]),
                     "diameter": float(kd.atoms(kd.first(v, "size"))[0]),
                     "drill": float(kd.atoms(kd.first(v, "drill"))[0])})
    pads = []
    for fp in pcb.footprints():
        for p in kp.footprint_pads_world(fp):
            w, h = float(p["w"]), float(p["h"])
            if float(p["rot"]) % 180 == 90:
                w, h = h, w
            hole = float(p["drill"][0]) if p["drill"] else 0.0
            pads.append({"net": p["net"][1] if p["net"] else "", "x": p["wx"], "y": p["wy"],
                         "shape": ["ELLIPSE" if p["shape"] == "circle" else "RECT", w, h],
                         "hole": {"data": ["ROUND", hole]} if hole else None, "padNumber": p["number"]})
    outline = [{"x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1]} for a, b in outline_segments(pcb)]
    return {"polygons": polygons, "tracks": tracks, "vias": vias, "pads": pads, "boardOutline": outline}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--net", default="GND")
    ap.add_argument("--layers", default=None, help="stitchvias layer names; default = every copper layer")
    ap.add_argument("--pitch", type=float)
    ap.add_argument("--via", default=None, help="size/drill mm; default from the project's Default class")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--audit-only", action="store_true")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    pcb_p = bd / f"{a.board}.kicad_pcb"
    pcb = kd.Pcb(pcb_p)
    from dsngen_k import project_rules
    layers = a.layers or ",".join(LAYER_ALIAS[l] for l in copper_layers(pcb))
    via = a.via or "{:g}/{:g}".format(*project_rules(a.board, pcb)["via"])
    nets = {kd._net_ref(n)[1] for n in kd.walk(pcb.root, "net") if kd._net_ref(n)}
    net = a.net if a.net in nets else ("/" + a.net if "/" + a.net in nets else a.net)
    if not any(kd.first(z, "filled_polygon") is not None for z in pcb.zones()):
        sys.exit("no filled zone on the board -- run coppergen_k --refill first")

    import stitchvias as sv
    sv.fetch_raw = lambda refresh=True: kicad_raw(pcb_p)
    os.environ["KICAD_PCB"] = str(pcb_p)
    out = HERE.parents[1] / ".tmp" / f"stitch-{a.board}.json"
    argv = ["--board", a.board, "--net", net, "--layers", layers, "--via", via, "--out", str(out)]
    if a.pitch:
        argv += ["--pitch", str(a.pitch)]
    if a.audit_only:
        argv.append("--audit-only")
    rc = sv.main(argv)
    if a.audit_only or not a.apply:
        return rc or 0
    plan = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    pts = plan.get("points") or plan.get("vias") or plan.get("accepted") or []
    if not pts:
        print("no vias accepted -- nothing written")
        return 0
    size, drill = (float(v) for v in via.split("/"))
    from coppergen_k import via_node, insert_at
    from viaclear_k import CopperIndex
    idx = CopperIndex(pcb, json.loads((bd / "netclasses.json").read_text(encoding="utf-8")))
    nodes, dropped = [], 0
    for v in pts:
        x, y = (v["at"] if isinstance(v, dict) else v)[:2]
        x, y = float(x), float(y)
        # the grid audit sees fills and top/bottom tracks; the index sees every pad SHAPE, every
        # layer's tracks and every hole (run 5: three stitching vias 0.11-0.19 mm from copper)
        if not idx.via_ok(x, y, size, drill, net):
            dropped += 1
            continue
        idx.add_via(x, y, size, drill, net)
        nodes.append(via_node(net, x, y, size, drill, copper_layers(pcb)))
    if dropped:
        print(f"{dropped} candidate(s) dropped by the copper index (pad shapes, inner-layer tracks, holes)")
    if not nodes:
        print("no vias survive the copper index -- nothing written")
        return 0
    i = insert_at(pcb.root)
    pcb.root[i:i] = nodes
    pcb.save(pcb_p)
    from kicadcli import KicadCli
    KicadCli().refill_zones(pcb_p)
    print(f"wrote {len(nodes)} stitching via(s), refilled; audit after:")
    return sv.main(["--board", a.board, "--net", net, "--layers", layers, "--via", via, "--audit-only"]) or 0


if __name__ == "__main__":
    sys.exit(main())
