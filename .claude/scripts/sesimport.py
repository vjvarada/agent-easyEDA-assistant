#!/usr/bin/env python3
"""sesimport.py -- convert a Freerouting .ses session back into a tracegen
plan, closing the dsngen -> freerouting -> board loop (stage 6 of
knowledge/pcb-layout-methodology.md).

Reads the Specctra session's network_out: every (wire (path <layer> <width>
x y x y ...)) becomes a tracegen trace, every (via "V600" x y) a via. Wires
whose (net, endpoints) match copper already on the live board (the fixed
`(type protect)` wiring dsngen exported -- freerouting sometimes echoes it
back) are dropped, so the import never doubles the deliberate routes.

Coordinates: the session inherits dsngen's unit space (um; dsngen UM=1000,
mm = value/1000). The session's own (resolution um N) is parsed and honored
if present -- freerouting 2.3.0 echoes "um 10" and emits coordinates in
1/10 um, which /10/1000 -> mm covers.

Usage:
    python sesimport.py board.ses -o plan.json     # convert only
    python tracegen.py plan.json --apply           # then apply + verify
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

LAYER = {"F.Cu": "TOP", "B.Cu": "BOTTOM"}
VIA_DRILL_MM = 0.3
VIA_DIA_MM = 0.6


def tokenize(text: str):
    return re.findall(r'\(|\)|"[^"]*"|[^\s()]+', text)


def parse(tokens, i=0):
    """Minimal s-expression reader -> nested lists of strings."""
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
    """Yield every sub-list whose head is `name`."""
    if isinstance(node, list):
        if node and node[0] == name:
            yield node
        for ch in node:
            yield from walk(ch, name)


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("ses")
    p.add_argument("-o", "--out", default="ses-import.plan.json")
    args = p.parse_args(argv)

    text = pathlib.Path(args.ses).read_text(encoding="utf-8",
                                            errors="replace")
    tree, _ = parse(tokenize(text))

    # unit scale: session coordinate value -> mm
    scale = 1.0 / 1000.0                      # plain um
    for res in walk(tree, "resolution"):
        if len(res) >= 3 and res[1] == "um":
            scale = 1.0 / (1000.0 * float(res[2]))
    print(f"resolution: {1/scale/1000:.0f} units per um-> scale {scale}")

    traces, vias = [], []
    for netnode in walk(tree, "net"):
        net = netnode[1] if len(netnode) > 1 else None
        if not isinstance(net, str):
            continue
        for wire in walk(netnode, "wire"):
            for path in walk(wire, "path"):
                layer = LAYER.get(path[1])
                if layer is None:
                    continue
                width_mm = float(path[2]) * scale
                nums = [float(v) for v in path[3:]]
                pts = [[round(nums[k] * scale, 4),
                        round(nums[k + 1] * scale, 4)]
                       for k in range(0, len(nums) - 1, 2)]
                if len(pts) >= 2:
                    traces.append({"net": net, "layer": layer,
                                   "width": round(width_mm, 3),
                                   "points": pts})
        for vianode in walk(netnode, "via"):
            nums = [v for v in vianode[2:] if re.fullmatch(r"-?\d+", v)]
            if len(nums) >= 2:
                vias.append({"net": net,
                             "at": [round(float(nums[0]) * scale, 4),
                                    round(float(nums[1]) * scale, 4)],
                             "drill": VIA_DRILL_MM,
                             "diameter": VIA_DIA_MM})

    # drop wires duplicating copper already on the board (fixed wiring echo)
    try:
        from edabridge import exj
        live = exj("""
const out = [];
for (const id of await eda.pcb_PrimitiveLine.getAllPrimitiveId()) {
  const l = await eda.pcb_PrimitiveLine.get(id);
  if (l && (l.layer === 1 || l.layer === 2) && l.net)
    out.push([l.net, l.startX*0.0254, l.startY*0.0254,
              l.endX*0.0254, l.endY*0.0254]);
}
return out;""", timeout=300) or []
    except Exception as e:                    # offline conversion still works
        print(f"WARN: no live dedupe ({e})")
        live = []

    def seg_key(net, a, b):
        a = (round(a[0], 2), round(a[1], 2))
        b = (round(b[0], 2), round(b[1], 2))
        return (net,) + (a + b if a <= b else b + a)

    existing = {seg_key(n, (x1, y1), (x2, y2))
                for n, x1, y1, x2, y2 in live}
    kept, dropped = [], 0
    for t in traces:
        segs = [(t["points"][k], t["points"][k + 1])
                for k in range(len(t["points"]) - 1)]
        if all(seg_key(t["net"], a, b) in existing for a, b in segs):
            dropped += 1
            continue
        kept.append(t)

    # re-stamp widths from the board's net-class table: the DSN carries only
    # two classes (power/default 0.2 mm = 7.87 mil, under the 8 mil floor),
    # so every imported trace gets max(router width, class width).
    ncfile = HERE.parent.parent / "boards" / "stratos2-avionics" / \
        "netclasses.json"
    if ncfile.exists():
        table = json.loads(ncfile.read_text(encoding="utf-8"))
        floor = table.get("min_trace_mil", 8) * 0.0254
        bumped = 0
        for t in kept:
            if t["width"] < floor - 1e-9:
                t["width"] = round(floor, 4)
                bumped += 1
        print(f"floor guard: {bumped} trace(s) bumped to "
              f"{table.get('min_trace_mil', 8)} mil (class widths come from "
              f"the router via dsngen fr_width; NEVER fatten routed copper "
              f"after the fact - it eats the router's clearance margins)")

    plan = {"name": pathlib.Path(args.ses).stem + "-import",
            "traces": kept, "vias": vias}
    pathlib.Path(args.out).write_text(json.dumps(plan, indent=1),
                                      encoding="utf-8")
    nets = {t["net"] for t in kept}
    print(f"{len(kept)} trace(s) ({dropped} duplicated fixed wires dropped), "
          f"{len(vias)} via(s), {len(nets)} net(s) -> {args.out}")
    print("apply with: python tracegen.py " + args.out + " --apply")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
