#!/usr/bin/env python3
"""PCB component placement executor: move/rotate components on the live PCB
from a placement plan JSON (mm), with dry-run, checkpoint and read-back verify.

  python pcbplace.py plan.json            # dry run
  python pcbplace.py plan.json --apply    # checkpoint, move, verify
  python pcbplace.py --dump               # current placements (mm) as plan JSON

Plan schema (mm; rotation in degrees; layer TOP/BOTTOM):
{
  "name": "tmc2209-cluster",
  "placements": [
    {"designator": "U5", "at": [45.0, 30.0], "rotation": 0, "layer": "TOP"},
    {"designator": "C7", "at": [1.8, -2.0], "relative_to": "U5"},
    {"designator": "R19", "rotation": 90}          // rotate in place
  ]
}
`relative_to`: offsets in that component's frame (its rotation applied), so a
datasheet's "input cap 1.8 mm from VS pin face" survives any anchor rotation.
Placement order = list order; a `relative_to` target is resolved AFTER earlier
list entries move it. Only fields present are changed. Never combine with a
device/footprint swap — this only moves what is already on the board.

The placement SOP (knowledge/sop-placement-routing.md) governs WHAT to place
where; this script only executes coordinates. Verify with the preview panel
(POST /api/refresh, GET /api/png?zoomComp=...) and re-run DRC after.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from edabridge import exj, preflight, DOC_PCB  # noqa: E402
from coppergen import mil, MM, transform, checkpoint  # noqa: E402


def require_pcb():
    info = exj("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
               " return {type: i && i.documentType};")
    if not info or info.get("type") != DOC_PCB:
        sys.exit("active document is not a PCB — activate the PCB tab first")


def fetch_components():
    js = """
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const out = {};
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (c && c.designator) out[c.designator] =
    {id, x: c.x, y: c.y, rot: c.rotation || 0, layer: c.layerId ?? c.layer,
     lock: !!c.primitiveLock};
}
return out;"""
    return exj(js, timeout=120)


def cmd_dump():
    comps = fetch_components()
    plan = {"name": "current-placements", "placements": [
        {"designator": d, "at": [round(c["x"] * MM, 3), round(c["y"] * MM, 3)],
         "rotation": c["rot"], "layer": "BOTTOM" if c["layer"] == 2 else "TOP"}
        for d, c in sorted(comps.items())]}
    print(json.dumps(plan, indent=2))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("plan", nargs="?", help="placement plan JSON")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--no-checkpoint", action="store_true")
    p.add_argument("--dump", action="store_true",
                   help="print current placements as a plan and exit")
    args = p.parse_args()

    preflight()
    require_pcb()
    if args.dump:
        cmd_dump()
        return
    if not args.plan:
        sys.exit("give a plan JSON or --dump")

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    comps = fetch_components()

    moves = []  # (designator, primId, {x?, y?, rotation?, layer?})
    # simulate as we go so relative_to sees post-move positions
    state = {d: dict(c) for d, c in comps.items()}
    skipped_locked = []
    # An unrecognised key is a SILENT no-op otherwise, and the read-back
    # verifier then confirms the truncated plan as "all placements match" --
    # because it can only check what it parsed. A solver that emitted "rot"
    # instead of "rotation" had four parts moved to the right coordinates at
    # the wrong angles, and every gate downstream reported success.
    KNOWN = {"designator", "at", "rotation", "layer", "relative_to", "note",
             "_note", "_doc"}
    for i, item in enumerate(plan.get("placements", [])):
        unknown = sorted(set(item) - KNOWN)
        if unknown:
            sys.exit(f"placement[{i}] ({item.get('designator', '?')}): "
                     f"unknown key(s) {unknown}. Did you mean 'rotation'? "
                     f"Known keys: {sorted(KNOWN)}")
    for item in plan.get("placements", []):
        des = item["designator"]
        if des not in state:
            sys.exit(f"'{des}' not found on the PCB")
        # THE LOCK CONTRACT: a locked part is the human's placement decision
        # (outline-relative connectors, mounting holes, committed ICs). This
        # tool never moves one -- not even when a plan asks -- so a stale
        # solver output can never undo a hand placement. Unlock in EasyEDA to
        # hand the part back to the solvers.
        if state[des].get("lock"):
            skipped_locked.append(des)
            continue
        prop = {}
        if "at" in item:
            if item.get("relative_to"):
                ref = state.get(item["relative_to"])
                if not ref:
                    sys.exit(f"relative_to '{item['relative_to']}' not found")
                anchor = {"x": ref["x"], "y": ref["y"], "rot": ref["rot"],
                          "mirrored": ref["layer"] == 2}
                prop["x"], prop["y"] = transform([item["at"]], anchor)[0]
            else:
                prop["x"], prop["y"] = mil(item["at"][0]), mil(item["at"][1])
        if "rotation" in item:
            prop["rotation"] = item["rotation"]
        if "layer" in item:
            prop["layer"] = 2 if item["layer"].upper() == "BOTTOM" else 1
        if not prop:
            continue
        moves.append((des, state[des]["id"], prop))
        state[des].update({k: v for k, v in prop.items()
                           if k in ("x", "y")})
        if "rotation" in prop:
            state[des]["rot"] = prop["rotation"]
        if "layer" in prop:
            state[des]["layer"] = prop["layer"]

    for des, _id, prop in moves:
        bits = []
        if "x" in prop:
            bits.append(f"-> ({prop['x']:.1f}, {prop['y']:.1f}) mil")
        if "rotation" in prop:
            bits.append(f"rot {prop['rotation']}°")
        if "layer" in prop:
            bits.append("BOTTOM" if prop["layer"] == 2 else "TOP")
        print(f"{des:8} {' '.join(bits)}")
    if skipped_locked:
        print(f"LOCKED (untouched, human placement wins): "
              + ", ".join(skipped_locked))
    if not moves:
        sys.exit("plan contains no effective moves")
    if not args.apply:
        print("dry run only — re-run with --apply")
        return

    ck = checkpoint(f"pcbplace {plan.get('name', Path(args.plan).stem)}")
    if ck:
        print(f"checkpoint {ck} taken")
    elif not args.no_checkpoint:
        sys.exit("checkpoint failed (preview server down?) — start it or "
                 "pass --no-checkpoint")

    payload = [{"id": pid, "prop": prop} for _d, pid, prop in moves]
    js = f"""
const moves = {json.dumps(payload)};
let ok = 0; const fails = [];
for (const m of moves) {{
  try {{
    const r = await eda.pcb_PrimitiveComponent.modify(m.id, m.prop);
    r ? ok++ : fails.push(m.id);
  }} catch (e) {{ fails.push(m.id + ':' + (e && e.message)); }}
}}
return {{ok, fails}};"""
    r = exj(js, timeout=180)
    print(f"moved {r.get('ok', 0)}/{len(moves)}; fails: {r.get('fails')}")

    # read-back verify
    after = fetch_components()
    bad = []
    for des, _pid, prop in moves:
        c = after.get(des, {})
        if "x" in prop and (abs(c.get("x", 1e9) - prop["x"]) > 0.5
                            or abs(c.get("y", 1e9) - prop["y"]) > 0.5):
            bad.append(f"{des} at ({c.get('x')}, {c.get('y')})")
        if "rotation" in prop and (
                (c.get("rot", 1e9) - prop["rotation"]) % 360 > 0.01
                and 360 - (c.get("rot", 1e9) - prop["rotation"]) % 360 > 0.01):
            # angles compare mod 360: the app reads -90 back as 270
            bad.append(f"{des} rot {c.get('rot')}")
    if bad:
        sys.exit("VERIFY FAILED: " + "; ".join(bad)
                 + " — restore the checkpoint")
    print("verified: all placements match the plan. Refresh the preview and "
          "eyeball it: curl -s -X POST localhost:3737/api/refresh")


if __name__ == "__main__":
    main()
