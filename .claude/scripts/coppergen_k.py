#!/usr/bin/env python3
"""coppergen_k.py -- copper plan JSON (mm) -> zones, copper fills, vias and thermal-via arrays
written into a `.kicad_pcb`, then a HEADLESS zone fill (`kicad-cli pcb drc --refill-zones
--save-board`, contract E6: Gerber export does NOT fill on the fly) and DRC.

    python coppergen_k.py --board <b> plan.json              # dry run: resolve + print
    python coppergen_k.py --board <b> plan.json --apply --refill
    python coppergen_k.py --board <b> --gnd-pours --apply --refill    # outline-wide plane-net zones
    python coppergen_k.py --board <b> --clear <plan-name> --apply     # remove what a plan drew

Plan schema (same as the EasyEDA `coppergen.py`; all coordinates mm; layers TOP/BOTTOM/INNERn or
KiCad names F.Cu/B.Cu/In1.Cu):
{
  "name": "u5-thermal",
  "anchor": {"designator": "U5"},          // plan coords in that part's frame (rotation applied,
                                           // x mirrored + TOP<->BOTTOM swapped on a bottom part)
  "pours": [{"net":"GND","layer":"TOP","points":[[x,y],...],"priority":1,"name":"U5-thermal",
             "connect":"thermal|solid|none|thru_hole_only","clearance":0.2,"min_thickness":0.25}],
  "fills": [{"net":"GND","layer":"TOP","points":[[x,y],...]}],    // unconditional copper: a
                                           // netted gr_poly -- NO auto-clearance, prove it first
  "keepouts": [{"layer":"TOP","points":[[x,y],...],"name":"rf-corner",       // a RULE AREA: no net;
             "tracks":false,"vias":false,"pour":false,"pads":true,"footprints":true}],  // false = not allowed
  "vias":  [{"net":"GND","at":[x,y],"drill":0.3,"diameter":0.6}],
  "via_arrays": [{"net":"GND","center":[0,0],"rows":3,"cols":3,"pitch":1.0,"drill":0.3,"diameter":0.6}]
}
KiCad zone priority: HIGHER wins (the opposite of the EasyEDA clamp problem: here a new pour can
outrank an existing one, so a heat spreader may be a pour). Every zone/fill this tool writes
carries `(name "coppergen:<plan>:<n>")` and every via a uuid5 of (plan, x, y), so `--clear` removes
exactly its own copper, vias included.

Net names are matched to the board (`GND`, or `/NAME` for a local label); an unknown net is
refused, never created.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
from kicaddoc import S, Sym  # noqa: E402
from pcbplace_k import anchor_transform, current  # noqa: E402
from dsngen_k import outline_segments, chain, copper_layers  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from kicadboard import layer_name, net_names as board_nets, require_net as net_on_board, insert_at, drc_hard  # noqa: E402,F401


def pts_node(points) -> list:
    return S("pts", *[S("xy", round(float(x), 4), round(float(y), 4)) for x, y in points])


def zone_node(net: str, layer: str, points, name: str, priority: int, connect: str, clearance: float,
              min_thickness: float, thermal_gap: float, thermal_bridge: float) -> list:
    cp = S("connect_pads")
    if connect == "solid":
        cp.append(Sym("yes"))
    elif connect == "none":
        cp.append(Sym("no"))
    elif connect == "thru_hole_only":
        cp.append(Sym("thru_hole_only"))
    cp.append(S("clearance", clearance))
    return S("zone", S("net", net), S("layer", layer), S("uuid", kd.new_uuid()), S("name", name),
             S("hatch", Sym("edge"), 0.5), S("priority", int(priority)), cp, S("min_thickness", min_thickness),
             S("fill", Sym("yes"), S("thermal_gap", thermal_gap), S("thermal_bridge_width", thermal_bridge)),
             S("polygon", pts_node(points)))


def fill_node(net: str, layer: str, points, name: str) -> list:
    return S("gr_poly", pts_node(points), S("stroke", S("width", 0), S("type", Sym("solid"))), S("fill", Sym("yes")),
             S("layer", layer), S("net", net), S("uuid", kd.new_uuid()), S("name", name))


def keepout_node(layer: str, points, name: str, tracks: bool, vias: bool, pour: bool, pads: bool, footprints: bool) -> list:
    """A RULE AREA (KiCad's keepout zone): no net, and `(keepout ...)` says what may not enter.
    The datasheet keep-out under the SIM800C's RF corner (SIM800C-KEEPOUT-AREA) is the first
    user: a ground pour flooded it and nothing warned, because the fetched footprint declares
    no keep-out at all."""
    kw = lambda ok: Sym("allowed" if ok else "not_allowed")
    return S("zone", S("net", 0), S("net_name", ""), S("layer", layer), S("uuid", kd.new_uuid()), S("name", name),
             S("hatch", Sym("edge"), 0.5), S("connect_pads", S("clearance", 0)), S("min_thickness", 0.25),
             S("keepout", S("tracks", kw(tracks)), S("vias", kw(vias)), S("pads", kw(pads)),
               S("copperpour", kw(pour)), S("footprints", kw(footprints))),
             S("fill", S("thermal_gap", 0.5), S("thermal_bridge_width", 0.5)),
             S("polygon", pts_node(points)))


def via_uuid(plan_name: str, x: float, y: float) -> str:
    """Deterministic id for a plan's via: --clear recomputes it from the via's own (at) and needs
    no sidecar; KiCad vias have no (name) node to tag, unlike zones and gr_polys."""
    import uuid as _uuid
    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"coppergen:{plan_name}:via:{round(x, 4)}:{round(y, 4)}"))


def via_node(net: str, x: float, y: float, size: float, drill: float, layers: list[str], plan_name: str | None = None) -> list:
    uid = via_uuid(plan_name, x, y) if plan_name else kd.new_uuid()
    return S("via", S("at", round(x, 4), round(y, 4)), S("size", size), S("drill", drill),
             S("layers", layers[0], layers[-1]), S("net", net), S("uuid", uid))


def expand(plan: dict, pcb: kd.Pcb, nets: set[str], layers: list[str]) -> list[list]:
    name = plan.get("name", "plan")
    anchor = None
    mirrored = False
    if plan.get("anchor"):
        anchor = current(pcb).get(plan["anchor"]["designator"])
        if not anchor:
            sys.exit(f"anchor {plan['anchor']['designator']} not on the board")
        mirrored = anchor["layer"] == "B.Cu"

    def xf(pt):
        return anchor_transform(anchor, float(pt[0]), float(pt[1])) if anchor else (float(pt[0]), float(pt[1]))

    nodes, n = [], 0
    for item in plan.get("pours", []):
        n += 1
        nodes.append(zone_node(net_on_board(item["net"], nets), layer_name(item["layer"], mirrored),
                               [xf(p) for p in item["points"]], f"coppergen:{name}:{n}:{item.get('name', 'pour')}",
                               item.get("priority", 0), item.get("connect", "thermal"), item.get("clearance", 0.2),
                               item.get("min_thickness", 0.25), item.get("thermal_gap", 0.5), item.get("thermal_bridge", 0.5)))
    for item in plan.get("fills", []):
        n += 1
        nodes.append(fill_node(net_on_board(item["net"], nets), layer_name(item["layer"], mirrored),
                               [xf(p) for p in item["points"]], f"coppergen:{name}:{n}:fill"))
    for item in plan.get("keepouts", []):
        n += 1
        nodes.append(keepout_node(layer_name(item["layer"], mirrored), [xf(p) for p in item["points"]],
                                  f"coppergen:{name}:{n}:{item.get('name', 'keepout')}",
                                  item.get("tracks", False), item.get("vias", False), item.get("pour", False),
                                  item.get("pads", True), item.get("footprints", True)))
    vias = list(plan.get("vias", []))
    for arr in plan.get("via_arrays", []):
        cx, cy = arr["center"]; rows, cols, pitch = arr["rows"], arr["cols"], arr["pitch"]
        for r in range(rows):
            for c in range(cols):
                vias.append({"net": arr["net"], "at": [cx + (c - (cols - 1) / 2) * pitch, cy + (r - (rows - 1) / 2) * pitch],
                             "drill": arr.get("drill", 0.3), "diameter": arr.get("diameter", 0.6)})
    for v in vias:
        x, y = xf(v["at"])
        nodes.append(via_node(net_on_board(v["net"], nets), x, y, v.get("diameter", 0.6), v.get("drill", 0.3), layers, plan_name=name))
    return nodes


def gnd_pour_plan(board: str, pcb: kd.Pcb, layers: list[str], want_layers: list[str] | None) -> dict:
    nc_p = kicadlib.board_dir(board) / "netclasses.json"
    nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p.exists() else {}
    plane = (nc.get("plane") or {}).get("nets") or ["GND"]
    ring = chain(outline_segments(pcb))
    pours = []
    for lay in (want_layers or layers):
        for net in plane:
            pours.append({"net": net, "layer": lay, "points": [list(p) for p in ring], "priority": 0,
                          "name": f"{net}-plane", "clearance": float((nc.get("drc_matrix_mm") or {}).get("copper_zone", 0.254))})
    return {"name": "gnd-pours", "pours": pours}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("plan", nargs="?")
    ap.add_argument("--gnd-pours", action="store_true")
    ap.add_argument("--layers", help="comma list for --gnd-pours (default: every copper layer)")
    ap.add_argument("--clear", metavar="PLAN_NAME")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--refill", action="store_true", help="headless zone fill after writing")
    a = ap.parse_args()
    pcb_p = kicadlib.board_dir(a.board) / f"{a.board}.kicad_pcb"
    pcb = kd.Pcb(pcb_p)
    layers = copper_layers(pcb)
    if a.clear:
        tag = f"coppergen:{a.clear}:"
        mine = [n for n in pcb.root if isinstance(n, list) and kd.tag(n) in ("zone", "gr_poly")
                and (kd.first(n, "name") or ["", ""])[1].startswith(tag)]
        for n in pcb.root:
            if isinstance(n, list) and kd.tag(n) == "via":
                at, uid = kd.first(n, "at"), kd.first(n, "uuid")
                if at is not None and uid is not None and str(uid[1]) == via_uuid(a.clear, float(at[1]), float(at[2])):
                    mine.append(n)
        print(f"{'removing' if a.apply else 'would remove'} {len(mine)} item(s) of plan {a.clear!r} "
              f"({sum(1 for n in mine if kd.tag(n) == 'via')} via(s) by their deterministic uuid)")
        if a.apply:
            for n in mine:
                pcb.root.remove(n)
            pcb.save(pcb_p)
        return 0
    if a.gnd_pours:
        plan = gnd_pour_plan(a.board, pcb, layers, [layer_name(l, False) for l in a.layers.split(",")] if a.layers else None)
    elif a.plan:
        plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    else:
        sys.exit("give a plan JSON, --gnd-pours, or --clear")
    nodes = expand(plan, pcb, board_nets(pcb), layers)
    kinds = {}
    for n in nodes:
        kinds[kd.tag(n)] = kinds.get(kd.tag(n), 0) + 1
    for n in nodes:
        t = kd.tag(n)
        net = kd._net_ref(kd.first(n, "net"))[1]
        lay = (kd.first(n, "layer") or kd.first(n, "layers"))[1]
        extra = f" {len(kd.all_(kd.first(kd.first(n, 'polygon') or n, 'pts') or [], 'xy'))} pt(s)" if t != "via" else f" at {kd.atoms(kd.first(n, 'at'))}"
        print(f"  {t:8} {net:10} {lay:6}{extra}")
    print(f"plan {plan.get('name')}: {kinds}")
    if not a.apply:
        print("dry run -- add --apply")
        return 0
    i = insert_at(pcb.root)
    pcb.root[i:i] = nodes
    pcb.save(pcb_p)
    print(f"wrote {pcb_p.name}: {len(pcb.zones())} zone(s) total")
    from kicadcli import KicadCli
    k = KicadCli()
    if a.refill:
        k.refill_zones(pcb_p)
        filled = sum(1 for z in kd.Pcb(pcb_p).zones() if kd.first(z, "filled_polygon") is not None)
        print(f"refilled: {filled}/{len(kd.Pcb(pcb_p).zones())} zone(s) carry a filled_polygon")
    rep = k.drc(pcb_p)
    hard = drc_hard(rep)
    print(f"DRC: {len(rep.unconnected)} unconnected, {len(hard)} hard error(s), {rep.count('warning')} warning(s)")
    for t, n in rep.by_type().items():
        print(f"   {n:4} {t}")
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
