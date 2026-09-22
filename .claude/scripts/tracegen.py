#!/usr/bin/env python3
"""Deliberate trace routing executor: draw copper traces (polylines of line
segments) and vias for specific nets from a routing plan JSON (mm).

This is for the nets the SOPs say to route BY HAND with intent — power feeds,
kelvin sense pairs, USB/CAN pairs, hot loops — not a general autorouter (use
pcb_Document.autoRouting (BETA) or Freerouting for the rest, see
knowledge/auto-placement-research.md).

  python tracegen.py plan.json            # dry run
  python tracegen.py plan.json --apply    # checkpoint, draw, report

Plan schema (mm; layer TOP/BOTTOM/INNERn):
{
  "name": "vm-feed",
  "anchor": {"designator": "U5"},        // optional, same frame as coppergen
  "traces": [
    {"net": "+24V", "layer": "TOP", "width": 1.0,
     "points": [[0, 0], [5.0, 0], [5.0, 3.2]]}
  ],
  "vias": [{"net": "+24V", "at": [5.0, 3.2], "drill": 0.4, "diameter": 0.8}]
}
Vias are created BEFORE the traces (a via created after the tracks that meet
it is never credited by the DRC ledger until recreated). A via that sits inside
an existing pour needs that pour recreated afterwards (delete + coppergen), or
the fill keeps no anti-pad and the DRC reports Copper Region to Via.
Each trace becomes consecutive pcb_PrimitiveLine.create segments. Width is per
trace; pick it from the ampacity SOP (sop-interconnect-highspeed.md §6). The
line's net param must match the pads it lands on — a wrong net here creates a
DRC short. Verify after: preview PNG + pcb_Drc.check.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from edabridge import exj, preflight, DOC_PCB  # noqa: E402
from coppergen import (mil, transform, resolve_anchor, checkpoint,  # noqa: E402
                       expand_vias, LAYER, FLIP)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("plan")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--no-checkpoint", action="store_true")
    args = p.parse_args()

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    preflight()
    info = exj("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
               " return {type: i && i.documentType};")
    if not info or info.get("type") != DOC_PCB:
        sys.exit("active document is not a PCB — activate the PCB tab first")

    anchor = None
    if plan.get("anchor"):
        anchor = resolve_anchor(plan["anchor"]["designator"])
        print(f"anchor {plan['anchor']['designator']}: "
              f"({anchor['x']:.1f}, {anchor['y']:.1f}) mil, "
              f"rot {anchor['rot']}°")

    segments = []
    for tr in plan.get("traces", []):
        lname = tr["layer"].upper()
        if anchor and anchor["mirrored"]:
            lname = FLIP.get(lname, lname)
        if lname not in LAYER:
            sys.exit(f"unknown layer '{tr['layer']}'")
        pts = transform(tr["points"], anchor)
        w = mil(tr.get("width", 0.254))
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            segments.append({"net": tr["net"], "layer": LAYER[lname],
                             "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": w})
    vias = []
    for v in expand_vias(plan):
        x, y = transform([v["at"]], anchor)[0]
        vias.append({"net": v["net"], "x": x, "y": y,
                     "hole": mil(v["drill"]), "dia": mil(v["diameter"])})

    for s in segments:
        print(f"trace {s['net']:10} L{s['layer']:2} "
              f"({s['x1']}, {s['y1']}) -> ({s['x2']}, {s['y2']}) w={s['w']}")
    print(f"{len(segments)} segments, {len(vias)} vias")
    if not segments and not vias:
        sys.exit("plan is empty")
    if not args.apply:
        print("dry run only — re-run with --apply")
        return

    ck = checkpoint(f"tracegen {plan.get('name', Path(args.plan).stem)}")
    if ck:
        print(f"checkpoint {ck} taken")
    elif not args.no_checkpoint:
        sys.exit("checkpoint failed (preview server down?) — start it or "
                 "pass --no-checkpoint")

    js = f"""
const segs = {json.dumps(segments)};
const vias = {json.dumps(vias)};
let ok = 0; const fails = [];
// VIAS FIRST. A via created AFTER the tracks that meet it stays "open" in the
// DRC connection ledger (the track into it and the stub out of it are listed,
// the via is not) until it is deleted and recreated -- verified 2026-09-19 on
// four test-point vias. Created before the tracks, the junction is credited.
for (const v of vias) {{
  try {{
    const r = await eda.pcb_PrimitiveVia.create(v.net, v.x, v.y, v.hole, v.dia);
    r ? ok++ : fails.push('via@' + v.x + ',' + v.y);
  }} catch (e) {{ fails.push('via@' + v.x + ':' + (e && e.message)); }}
}}
for (const s of segs) {{
  try {{
    const r = await eda.pcb_PrimitiveLine.create(
      s.net, s.layer, s.x1, s.y1, s.x2, s.y2, s.w);
    r ? ok++ : fails.push('seg@' + s.x1 + ',' + s.y1);
  }} catch (e) {{ fails.push('seg@' + s.x1 + ':' + (e && e.message)); }}
}}
return {{ok, fails}};"""
    r = exj(js, timeout=180)
    total = len(segments) + len(vias)
    print(f"created {r.get('ok', 0)}/{total}; fails: {r.get('fails')}")
    if r.get("fails"):
        sys.exit("some primitives failed — inspect, or restore the checkpoint")
    print("done. Verify: POST localhost:3737/api/refresh, PNG with net= "
          "highlight, and run pcb_Drc.check for shorts/clearance.")


if __name__ == "__main__":
    main()
