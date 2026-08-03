#!/usr/bin/env python3
"""Net classes, differential pairs and per-net rule binding on the live PCB.

  python netclass.py list                    # classes, diff pairs, rule names
  python netclass.py apply plan.json         # create/extend from a plan

Plan schema:
{
  "classes": [
    {"name": "POWER_24V", "nets": ["+24V", "HE0_PWR"], "color": "#E74C3C"}
  ],
  "diff_pairs": [
    {"name": "CANBUS", "p": "CANH", "n": "CANL"}
  ],
  "net_rules": [
    {"net": "+24V", "Safe Spacing": "24V-clearance", "Track": "power-track"}
  ]
}

Facts that shape this tool (verified live 2026-07-26, desktop V3.2.149):
- createDifferentialPair and overwriteNetRules WORK (round-trip verified).
- createNetClass and createEqualLengthNetGroup return undefined and create
  NOTHING (silent no-op; UI-gated like the DRC config). This script detects
  the no-op by read-back and prints the Net Class Manager UI fallback with
  the class/net list ready to enter.
- "net_rules" bind nets to NAMED rule items ("Safe Spacing": "<item name>").
  The named items must already exist in the current rule configuration —
  creating rule items via API no-ops on this build (memory:
  easyeda-drc-config-gated), so define items once in the UI
  (Design → Design Rule...), then bind them here. `list` shows what exists.
- The net-class DRC template to apply for printer boards lives in
  knowledge/pcb-design-rules.md; 24 V/48 V clearance numbers in
  knowledge/sop-interconnect-highspeed.md §9.
"""
import argparse
import json
import sys
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from edabridge import exj, preflight, DOC_PCB  # noqa: E402


def require_pcb():
    info = exj("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
               " return {type: i && i.documentType};")
    if not info or info.get("type") != DOC_PCB:
        sys.exit("active document is not a PCB — activate the PCB tab first")


def cmd_list(_args):
    r = exj("""
const classes = await eda.pcb_Drc.getAllNetClasses();
const pairs = await eda.pcb_Drc.getAllDifferentialPairs();
const rules = await eda.pcb_Drc.getNetRules();
const conf = await eda.pcb_Drc.getCurrentRuleConfigurationName();
const nonDefault = rules.filter(x =>
  Object.entries(x).some(([k, v]) =>
    !['type','name','targetNet'].includes(k) && v && v !== 'default'));
return {conf, classes, pairs, nonDefault};""", timeout=60)
    print(f"rule configuration: {r.get('conf')}")
    print("net classes:")
    for c in r.get("classes") or []:
        print(f"  {json.dumps(c)}")
    print("differential pairs:")
    for d in (r.get("pairs") or []):
        print(f"  {json.dumps(d)}")
    print("nets with non-default rule bindings:")
    for n in r.get("nonDefault") or []:
        print(f"  {json.dumps(n)}")


def cmd_apply(args):
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    board_nets = set(exj("return await eda.pcb_Net.getAllNetName();",
                         timeout=60) or [])
    for cls in plan.get("classes", []):
        missing = [n for n in cls["nets"] if n not in board_nets]
        if missing:
            sys.exit(f"class {cls['name']}: nets not on board: {missing}")
    for pr in plan.get("diff_pairs", []):
        for net in (pr["p"], pr["n"]):
            if net not in board_nets:
                sys.exit(f"diff pair {pr['name']}: net '{net}' not on board")

    manual = []
    for cls in plan.get("classes", []):
        r = exj(f"""
await eda.pcb_Drc.createNetClass(
  {json.dumps(cls['name'])}, {json.dumps(cls['nets'])},
  {json.dumps(cls.get('color', '#3498DB'))});
let all = await eda.pcb_Drc.getAllNetClasses();
if (!all.some(c => (c.name || c.netClassName) === {json.dumps(cls['name'])}))
  {{
  await eda.pcb_Drc.addNetToNetClass(
    {json.dumps(cls['name'])}, {json.dumps(cls['nets'])});
  all = await eda.pcb_Drc.getAllNetClasses();
}}
return {{ok: all.some(c =>
  (c.name || c.netClassName) === {json.dumps(cls['name'])})}};""", timeout=60)
        if r.get("ok"):
            print(f"class {cls['name']}: ok")
        else:
            # verified 2026-07-26 on V3.2.149: createNetClass /
            # createEqualLengthNetGroup return undefined and create nothing
            # (UI-gated, like the DRC config); diff pairs + net rules DO work
            manual.append(cls)
            print(f"class {cls['name']}: API no-op on this build — create in "
                  f"the UI")
    if manual:
        print("UI fallback — Design → Net Class Manager..., add:")
        for cls in manual:
            print(f"  {cls['name']}: {', '.join(cls['nets'])}")

    for pr in plan.get("diff_pairs", []):
        r = exj(f"""
return {{ok: await eda.pcb_Drc.createDifferentialPair(
  {json.dumps(pr['name'])}, {json.dumps(pr['p'])},
  {json.dumps(pr['n'])})}};""", timeout=60)
        print(f"diff pair {pr['name']} ({pr['p']}/{pr['n']}): "
              f"{'ok' if r.get('ok') else 'FAILED (already exists?)'}")

    if plan.get("net_rules"):
        rules = [{"type": "net", "name": nr["net"],
                  **{k: v for k, v in nr.items() if k != "net"}}
                 for nr in plan["net_rules"]]
        r = exj(f"""
return {{ok: await eda.pcb_Drc.overwriteNetRules({json.dumps(rules)})}};""",
                timeout=60)
        print(f"net rule bindings: {'ok' if r.get('ok') else 'FAILED'}")
        after = exj("return await eda.pcb_Drc.getNetRules();", timeout=60)
        by_name = {x.get("name"): x for x in (after or [])}
        for nr in plan["net_rules"]:
            live = by_name.get(nr["net"], {})
            for k, v in nr.items():
                if k == "net":
                    continue
                if live.get(k) != v:
                    print(f"  WARNING: {nr['net']}.{k} reads back "
                          f"{live.get(k)!r}, wanted {v!r} — does the named "
                          f"rule item exist in the rule configuration?")
    print("done — run pcb_Drc.check (or Design → Check DRC) to apply.")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("apply")
    a.add_argument("plan")
    args = p.parse_args()
    preflight()
    require_pcb()
    {"list": cmd_list, "apply": cmd_apply}[args.cmd](args)


if __name__ == "__main__":
    main()
