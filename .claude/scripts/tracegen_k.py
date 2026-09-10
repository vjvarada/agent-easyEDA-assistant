#!/usr/bin/env python3
"""tracegen_k.py -- deliberate traces and vias from a routing plan JSON (mm) into a `.kicad_pcb`:
the nets the SOPs say to route BY HAND with intent (power feeds, kelvin sense, hot loops, RF),
with the offline `plancheck` gate before the write and `kicad-cli pcb drc` after it.

    python tracegen_k.py --board <b> plan.json            # dry run + plancheck
    python tracegen_k.py --board <b> plan.json --apply    # write, DRC
    python tracegen_k.py --board <b> plan.json --apply --lock   # `(locked yes)` on every item:
                                                          # a hand route the autorouters must
                                                          # never rip up (dsngen_k exports it
                                                          # as protected wiring anyway)

Plan schema (same as the EasyEDA `tracegen.py`; mm; layers TOP/BOTTOM/INNERn or KiCad names):
{
  "name": "vm-feed",
  "anchor": {"designator": "U5"},          // optional: coordinates in that part's frame
  "traces": [{"net": "VBB", "layer": "TOP", "width": 1.0, "points": [[0,0],[5,0],[5,3.2]]}],
  "vias":   [{"net": "VBB", "at": [5, 3.2], "drill": 0.4, "diameter": 0.9}],
  "via_arrays": [...]                      // as coppergen_k
}
Net names are matched to the board (`VBB`, or `/NAME` for a local label); a net not on the
board is refused. Width below the board minimum is refused too (the DRC would).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
from kicaddoc import S, Sym  # noqa: E402
from coppergen_k import layer_name, board_nets, net_on_board, via_node, insert_at, expand  # noqa: E402
from pcbplace_k import anchor_transform, current  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def segments_from(plan: dict, pcb: kd.Pcb, nets: set[str], floor: float, lock: bool) -> list[list]:
    anchor = None
    mirrored = False
    if plan.get("anchor"):
        anchor = current(pcb).get(plan["anchor"]["designator"])
        if not anchor:
            sys.exit(f"anchor {plan['anchor']['designator']} not on the board")
        mirrored = anchor["layer"] == "B.Cu"

    def xf(pt):
        return anchor_transform(anchor, float(pt[0]), float(pt[1])) if anchor else (float(pt[0]), float(pt[1]))

    nodes = []
    for tr in plan.get("traces", []):
        net = net_on_board(tr["net"], nets)
        lay = layer_name(tr["layer"], mirrored)
        w = float(tr.get("width", 0.25))
        if floor and w < floor - 1e-9:
            sys.exit(f"trace on {tr['net']} is {w} mm wide, below the board minimum {floor} mm")
        pts = [xf(p) for p in tr["points"]]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            if (x1, y1) == (x2, y2):
                continue
            n = S("segment", S("start", round(x1, 4), round(y1, 4)), S("end", round(x2, 4), round(y2, 4)),
                  S("width", w), S("layer", lay))
            if lock:
                n.append(S("locked", Sym("yes")))
            n += [S("net", net), S("uuid", kd.new_uuid())]
            nodes.append(n)
    return nodes


def plancheck_plan(plan: dict, pcb: kd.Pcb) -> dict:
    """plancheck wants absolute mm coordinates and TOP/BOTTOM layer names."""
    anchor = current(pcb).get(plan["anchor"]["designator"]) if plan.get("anchor") else None
    mirrored = bool(anchor and anchor["layer"] == "B.Cu")
    xf = (lambda p: list(anchor_transform(anchor, float(p[0]), float(p[1])))) if anchor else (lambda p: [float(p[0]), float(p[1])])
    inv = {"F.Cu": "TOP", "B.Cu": "BOTTOM"}
    out = {"name": plan.get("name", "plan"), "traces": [], "vias": []}
    for tr in plan.get("traces", []):
        lay = layer_name(tr["layer"], mirrored)
        out["traces"].append({"net": tr["net"], "layer": inv.get(lay, lay), "width": float(tr.get("width", 0.25)),
                              "points": [xf(p) for p in tr["points"]]})
    for v in plan.get("vias", []):
        out["vias"].append({"net": v["net"], "at": xf(v["at"]), "drill": v.get("drill", 0.3), "diameter": v.get("diameter", 0.6)})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("plan")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--lock", action="store_true")
    ap.add_argument("--no-plancheck", action="store_true")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    pcb_p = bd / f"{a.board}.kicad_pcb"
    pcb = kd.Pcb(pcb_p)
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    nets = board_nets(pcb)
    pro_p = bd / f"{a.board}.kicad_pro"
    floor = 0.0
    if pro_p.exists():
        floor = float((((kd.load_pro(pro_p).get("board") or {}).get("design_settings") or {}).get("rules") or {}).get("min_track_width") or 0)
    from dsngen_k import copper_layers
    layers = copper_layers(pcb)
    segs = segments_from(plan, pcb, nets, floor, a.lock)
    via_plan = {"name": plan.get("name"), "anchor": plan.get("anchor"), "vias": plan.get("vias", []), "via_arrays": plan.get("via_arrays", [])}
    vias = expand(via_plan, pcb, nets, layers)
    if a.lock:
        for v in vias:
            v.insert(v.index(kd.first(v, "net")), S("locked", Sym("yes")))
    for s in segs:
        print(f"  segment {kd._net_ref(kd.first(s, 'net'))[1]:10} {kd.first(s, 'layer')[1]:7} "
              f"{kd.atoms(kd.first(s, 'start'))} -> {kd.atoms(kd.first(s, 'end'))} w {kd.atoms(kd.first(s, 'width'))[0]}")
    print(f"{len(segs)} segment(s), {len(vias)} via(s)")
    if not segs and not vias:
        sys.exit("plan is empty")
    if not a.no_plancheck:
        tmp = HERE.parents[1] / ".tmp"
        tmp.mkdir(exist_ok=True)
        subprocess.run([sys.executable, str(HERE / "kicadsnap.py"), str(pcb_p), "--pads"], capture_output=True, text=True,
                       cwd=str(HERE.parents[1]), env={**os.environ, "AGENT_CACHE_DIR": str(HERE / "cache-kicad")})
        pc_plan = tmp / f"tracegen-{a.board}.plancheck.json"
        pc_plan.write_text(json.dumps(plancheck_plan(plan, pcb)), encoding="utf-8")
        r = subprocess.run([sys.executable, str(HERE / "plancheck.py"), str(pc_plan)], capture_output=True, text=True,
                           cwd=str(HERE.parents[1]), env={**os.environ, "AGENT_CACHE_DIR": str(HERE / "cache-kicad")})
        tail = [l for l in r.stdout.splitlines() if l.strip()][-4:]
        print("plancheck:", " | ".join(tail))
        if r.returncode:
            print("plancheck FAILED -- fix the plan (or --no-plancheck to let DRC judge)")
            return 1
        # plancheck is blind to copper already on the board; routecheck judges against it
        subprocess.run([sys.executable, str(HERE / "kicadsnap.py"), str(pcb_p), "--geom"], capture_output=True, text=True,
                       cwd=str(HERE.parents[1]), env={**os.environ, "AGENT_CACHE_DIR": str(HERE / "cache-kicad")})
        r = subprocess.run([sys.executable, str(HERE / "routecheck.py"), str(pc_plan)], capture_output=True, text=True,
                           cwd=str(HERE.parents[1]), env={**os.environ, "AGENT_CACHE_DIR": str(HERE / "cache-kicad")})
        tail = [l for l in r.stdout.splitlines() if l.strip()][-3:]
        print("routecheck:", " | ".join(tail))
        if r.returncode:
            print("routecheck FAILED -- the plan collides with existing copper")
            return 1
    if not a.apply:
        print("dry run -- add --apply")
        return 0
    i = insert_at(pcb.root)
    pcb.root[i:i] = segs + vias
    pcb.save(pcb_p)
    from kicadcli import KicadCli
    rep = KicadCli().drc(pcb_p)
    hard = [v for v in rep.violations if v.severity == "error" and v.type != "unconnected_items"]
    print(f"wrote {pcb_p.name}; DRC {len(rep.unconnected)} unconnected, {len(hard)} hard error(s)")
    for t, n in rep.by_type().items():
        print(f"   {n:4} {t}")
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
