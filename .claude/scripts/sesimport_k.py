#!/usr/bin/env python3
"""sesimport_k.py -- Freerouting `.ses` session -> segments and vias written into the
`.kicad_pcb`, closing the dsngen_k -> freerouting -> board loop, then `kicad-cli pcb drc`.

    python sesimport_k.py --board <b> --ses .tmp/<b>.ses            # dry run: counts only
    python sesimport_k.py --board <b> --ses .tmp/<b>.ses --apply    # write + DRC

Coordinates: the session inherits dsngen_k's unit space (um, resolution 10, y NEGATED); the
`.dsn.meta.json` beside the DSN is read for the via size/drill and layer names, and the
session's own `(resolution um N)` is honoured. Wires that duplicate copper already on the
board (Freerouting echoes `(type protect)` wiring back) are dropped, so an import never doubles
a hand-routed net. Widths are what the router laid -- they came from the project's net classes
through dsngen_k -- and are never fattened afterwards (that eats the router's clearance
margins; the tier's `min` in the .kicad_dru is what makes a narrower pad entry legal).

Verification after `--apply`: re-read the file (segment/via counts), then DRC: unconnected
items and clearance errors are printed and the exit code is 1 on any clearance/short error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
import kicadboard as kb  # noqa: E402
from kicaddoc import S, Sym  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def tokenize(text: str):
    return re.findall(r'\(|\)|"[^"]*"|[^\s()]+', text)


def parse(tokens, i=0):
    out = []
    while i < len(tokens):
        t = tokens[i]
        if t == "(":
            node, i = parse(tokens, i + 1)
            out.append(node)
        elif t == ")":
            return out, i + 1
        else:
            out.append(t.strip('"'))
            i += 1
    return out, i


def walk(node, name):
    if isinstance(node, list):
        if node and node[0] == name:
            yield node
        for ch in node:
            yield from walk(ch, name)


def read_session(ses: Path, meta: dict) -> tuple[list[dict], list[dict]]:
    tree, _ = parse(tokenize(ses.read_text(encoding="utf-8", errors="replace")))
    scale = 1.0 / 1000.0
    for res in walk(tree, "resolution"):
        if len(res) >= 3 and res[1] == "um":
            scale = 1.0 / (1000.0 * float(res[2]))
    ysign = -1.0 if meta.get("y_negated", True) else 1.0
    layers = set(meta.get("layers") or ["F.Cu", "B.Cu"])
    traces, vias = [], []
    for netnode in walk(tree, "net"):
        net = netnode[1] if len(netnode) > 1 and isinstance(netnode[1], str) else None
        if net is None:
            continue
        for wire in walk(netnode, "wire"):
            for path in walk(wire, "path"):
                if path[1] not in layers:
                    continue
                width = float(path[2]) * scale
                nums = [float(v) for v in path[3:] if isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v)]
                pts = [(round(nums[k] * scale, 4), round(ysign * nums[k + 1] * scale, 4)) for k in range(0, len(nums) - 1, 2)]
                for a, b in zip(pts, pts[1:]):
                    if a != b:
                        traces.append({"net": net, "layer": path[1], "width": round(width, 4), "a": a, "b": b})
        for vianode in walk(netnode, "via"):
            nums = [v for v in vianode[2:] if isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v)]
            if len(nums) >= 2:
                vias.append({"net": net, "at": (round(float(nums[0]) * scale, 4), round(ysign * float(nums[1]) * scale, 4)),
                             "padstack": str(vianode[1]) if len(vianode) > 1 and isinstance(vianode[1], str) else ""})
    return traces, vias


def existing_keys(pcb: kd.Pcb) -> set[tuple]:
    keys = set()
    for s in pcb.segments():
        ref = kd._net_ref(kd.first(s, "net")); net = ref[1] if ref else ""
        a = tuple(round(float(v), 2) for v in kd.atoms(kd.first(s, "start"))[:2])
        b = tuple(round(float(v), 2) for v in kd.atoms(kd.first(s, "end"))[:2])
        keys.add((net,) + (a + b if a <= b else b + a))
    return keys


def existing_vias(pcb: kd.Pcb) -> set[tuple]:
    out = set()
    for v in pcb.vias():
        ref = kd._net_ref(kd.first(v, "net")); net = ref[1] if ref else ""
        a = tuple(round(float(x), 2) for x in kd.atoms(kd.first(v, "at"))[:2])
        out.add((net,) + a)
    return out



def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--ses", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--lock", action="store_true", help="write the imported copper LOCKED (a critical-net pass that later passes must route around)")
    a = ap.parse_args()
    ses = Path(a.ses)
    meta_p = ses.with_suffix(".dsn.meta.json")
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
    pcb_p = kicadlib.board_dir(a.board) / f"{a.board}.kicad_pcb"
    pcb = kd.Pcb(pcb_p)
    traces, vias = read_session(ses, meta)
    # Only nets the BOARD has (2026-09-17): dsngen exports an ignored pad as its own obstacle net
    # (IGNPAD_n / PLANEPAD_n) and the pad's existing protected copper under that name; the session
    # echoes it back, and importing it created 12 phantom nets and 11 shorts on the first comms run.
    board_nets = set(kb.net_names(pcb))
    ghosts = sorted({t["net"] for t in traces if t["net"] not in board_nets} | {v["net"] for v in vias if v["net"] not in board_nets})
    if ghosts:
        print(f"dropped {sum(1 for t in traces if t['net'] in ghosts)} segment(s) / {sum(1 for v in vias if v['net'] in ghosts)} via(s) "
              f"on {len(ghosts)} net(s) the board does not have (obstacle pads echoed by the session): {', '.join(ghosts[:6])}{' ...' if len(ghosts) > 6 else ''}")
        traces = [t for t in traces if t["net"] not in ghosts]
        vias = [v for v in vias if v["net"] not in ghosts]
    ek, ev = existing_keys(pcb), existing_vias(pcb)
    # keys were rounded to 2 dp; compare on the same rounding
    def tkey(t):
        a = tuple(round(v, 2) for v in t["a"]); b = tuple(round(v, 2) for v in t["b"])
        return (t["net"],) + (a + b if a <= b else b + a)
    keep_t = [t for t in traces if tkey(t) not in ek]
    keep_v = [v for v in vias if (v["net"],) + tuple(round(x, 2) for x in v["at"]) not in ev]
    # a via Freerouting left on an UNROUTED net has copper on one layer only (the route stopped
    # there); KiCad flags it via_dangling. Keep only vias that segments reach on >= 2 layers.
    def layers_at(v):
        x, y = v["at"]
        return {t["layer"] for t in traces if t["net"] == v["net"]
                and (abs(t["a"][0] - x) < 0.01 and abs(t["a"][1] - y) < 0.01 or abs(t["b"][0] - x) < 0.01 and abs(t["b"][1] - y) < 0.01)}
    dangling = [v for v in keep_v if len(layers_at(v)) < 2]
    if dangling:
        print(f"dropped {len(dangling)} dangling via(s) on unfinished routes: {sorted({v['net'] for v in dangling})}")
        keep_v = [v for v in keep_v if v not in dangling]
    nets = sorted({t["net"] for t in keep_t})
    print(f"session: {len(traces)} segment(s), {len(vias)} via(s); new: {len(keep_t)} segment(s), {len(keep_v)} via(s) on {len(nets)} net(s): {', '.join(nets)}")
    if not a.apply:
        print("dry run -- add --apply to write")
        return 0
    via = meta.get("via") or {"size": 0.6, "drill": 0.3}
    via_sets = meta.get("vias") or {}
    layers = meta.get("layers") or ["F.Cu", "B.Cu"]
    # FLOOR GUARD: Freerouting necks a trace to the PAD width on entry (0.186 mm into a QFN pad
    # against a 0.2 mm board minimum, n600 2026-09-10). Only the board minimum is enforced here,
    # never the class width -- fattening routed copper eats the router's clearance margins.
    pro_p = pcb_p.with_suffix(".kicad_pro")
    floor = kb.min_track_width(pro_p)
    bumped = 0
    for t in keep_t:
        if floor and t["width"] < floor - 1e-9:
            t["width"] = round(floor, 4); bumped += 1
    if bumped:
        print(f"floor guard: {bumped} segment(s) narrower than the board minimum {floor} mm raised to it")
    at = kb.insert_at(pcb.root, before=kb.BEFORE_ZONES)   # tracks go before the zones, as KiCad writes them
    nodes = []
    lockn = [S("locked", Sym("yes"))] if a.lock else []
    # a pipeline lock carries a uuid derived from its own geometry (kicadboard.auto_uuid), so
    # ripup_k --auto-locked can tell it from a human's lock and remove it before a re-place
    for t in keep_t:
        uid = kb.auto_uuid("autolock", t["net"], round(float(t["a"][0]), 4), round(float(t["a"][1]), 4),
                           round(float(t["b"][0]), 4), round(float(t["b"][1]), 4)) if a.lock else kd.new_uuid()
        nodes.append(S("segment", S("start", t["a"][0], t["a"][1]), S("end", t["b"][0], t["b"][1]), S("width", t["width"]), *lockn,
                       S("layer", t["layer"]), S("net", t["net"]), S("uuid", uid)))
    for v in keep_v:
        uid = kb.auto_uuid("autolock", v["net"], round(float(v["at"][0]), 4), round(float(v["at"][1]), 4)) if a.lock else kd.new_uuid()
        vs = via_sets.get(v.get("padstack", ""), via)
        nodes.append(S("via", S("at", v["at"][0], v["at"][1]), S("size", float(vs["size"])), S("drill", float(vs["drill"])), *lockn,
                       S("layers", layers[0], layers[-1]), S("net", v["net"]), S("uuid", uid)))
    pcb.root[at:at] = nodes
    pcb.save(pcb_p)
    pcb2 = kd.Pcb(pcb_p)
    print(f"wrote {pcb_p.name}: now {len(pcb2.segments())} segment(s), {len(pcb2.vias())} via(s)")
    from kicadcli import KicadCli
    rep = KicadCli().drc(pcb_p)
    hard = kb.drc_hard(rep)
    print(f"DRC: {len(rep.unconnected)} unconnected, {len(hard)} hard error(s), {rep.count('warning')} warning(s)")
    for t, n in rep.by_type().items():
        print(f"   {n:4} {t}")
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
