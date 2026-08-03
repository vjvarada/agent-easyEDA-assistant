#!/usr/bin/env python3
"""Reusable parametric subcircuit blocks (local re-creation of easyeda-copilot's
cloud "reused blocks", MIT-inspired concept, no cloud).

A block is a VERIFIED plan fragment (schlayout blocks[] + nets[]) with:
  - ports:      external nets written as {PORT_NAME} templates inside nets[]
                (the block's iface, in aeCAD terms)
  - parameters: numeric operating values with min/nominal/max + allow_recalc
  - recalc:     formulas that recompute passive values when parameters change
  - sourcing:   parts carry lcsc ids only when verified; otherwise lcsc=null +
                a search query to resolve via jlcpcb-parts MCP / lib_Device
  - subblocks:  optional composition (aeCAD netlist-DSL pattern): a block may
                instantiate other blocks and wire them by mapping child ports
                onto its own nets/ports:
                  "subblocks": [{"id": "FB", "use": "feedback-divider",
                                 "map": {"VOUT": "{PORT_VOUT}", "FB": "N_FB",
                                         "GND": "GND"},
                                 "params": {"VOUT": 5.0}}]
                Map targets resolve in the PARENT frame ({PORT_X} = parent
                port, other names = parent-internal nets). Results merge into
                one flat plan fragment; same-name nets merge pin lists.

Env: EDA_BLOCKS_DIR overrides the library dir (default knowledge/blocks/).

Commands:
  python blocks.py list
  python blocks.py search "3.3v regulator"
  python blocks.py show <name>
  python blocks.py instantiate <name> [--map PORT=NET,...] [--param P=V,...] [--prefix X_]

`instantiate` prints a JSON plan fragment ready to merge into a schlayout plan:
unmapped ports become NC_<name>_<port> nets (never silently shared), part ids
get the prefix, and recalculated components appear in "sourcing" with their new
value + LCSC query — resolve those before running schlayout/schgen.
"""
import argparse
import ast
import json
import math
import operator
import os
import re
import sys
from pathlib import Path

BLOCKS_DIR = Path(os.environ.get("EDA_BLOCKS_DIR")
                  or Path(__file__).resolve().parent.parent.parent
                  / "knowledge" / "blocks")

# ---------------------------------------------------------------- value parse

_SUFFIX = {
    "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3,
    "k": 1e3, "K": 1e3, "M": 1e6, "meg": 1e6, "G": 1e9, "R": 1.0, "": 1.0,
}
_VALUE_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(meg|[pnuµmkKMGR]?)\s*(?:ohm|Ohm|F|H|V|A|Hz)?\s*$")


def parse_value(text):
    """'4.7k'->4700, '10nF'->1e-8, '60R'->60. None if unparseable."""
    if isinstance(text, (int, float)):
        return float(text)
    m = _VALUE_RE.match(str(text))
    if not m:
        # 4k7-style
        m2 = re.match(r"^\s*(\d+)([pnuµmkKMG])(\d+)\s*$", str(text))
        if m2:
            return (float(m2.group(1)) + float("0." + m2.group(3))) * _SUFFIX[m2.group(2)]
        return None
    return float(m.group(1)) * _SUFFIX[m.group(2)]


def format_value(value, unit):
    """Engineering notation with two decimals + the block's declared unit
    ('52.50kOhm', '4.70nF')."""
    for factor, prefix in ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""),
                           (1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p")):
        if abs(value) >= factor:
            return f"{value / factor:.2f}{prefix}{unit}"
    return f"{value:.2f}{unit}"


# ---------------------------------------------------------------- safe eval

_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg,
    ast.UAdd: operator.pos, ast.Mod: operator.mod,
}
_FUNCS = {"sqrt": math.sqrt, "log": math.log, "log10": math.log10,
          "min": min, "max": max, "abs": abs, "round": round}


def safe_eval(expr, variables):
    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in variables:
                return variables[node.id]
            raise ValueError(f"unknown variable '{node.id}'")
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id in _FUNCS:
            return _FUNCS[node.func.id](*[ev(a) for a in node.args])
        raise ValueError(f"disallowed expression node: {ast.dump(node)[:60]}")
    return ev(ast.parse(expr, mode="eval"))


# ---------------------------------------------------------------- library

def load_blocks():
    blocks = {}
    if not BLOCKS_DIR.is_dir():
        return blocks
    for path in sorted(BLOCKS_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            blocks[data["name"]] = data
        except Exception as err:  # noqa: BLE001
            print(f"warning: skipping {path.name}: {err}", file=sys.stderr)
    return blocks


def score(block, query):
    terms = [t for t in re.split(r"[\s,]+", query.lower()) if t]
    hay_strong = " ".join([block["name"], " ".join(block.get("tags", [])),
                           block.get("category", "")]).lower()
    hay_weak = (block.get("description", "") + " "
                + " ".join(block.get("ports", {}).keys())).lower()
    s = 0
    for term in terms:
        if term in hay_strong:
            s += 3
        elif term in hay_weak:
            s += 1
    return s


# ---------------------------------------------------------------- commands

def cmd_list(blocks, _args):
    for b in blocks.values():
        params = ",".join(b.get("parameters", {}).keys()) or "-"
        print(f"{b['name']:28} [{b.get('category','')}] params:{params} — {b.get('description','')[:80]}")


def cmd_search(blocks, args):
    ranked = sorted(((score(b, args.query), b) for b in blocks.values()),
                    key=lambda t: -t[0])
    hits = [(s, b) for s, b in ranked if s > 0]
    if not hits:
        print("no matching blocks")
        return
    for s, b in hits:
        print(f"{s:3}  {b['name']:28} — {b.get('description','')[:90]}")


def cmd_show(blocks, args):
    block = blocks.get(args.name)
    if not block:
        sys.exit(f"no block named '{args.name}'")
    print(json.dumps(block, indent=2))


def build_instance(blocks, name, port_map, params, prefix, _stack=()):
    """Instantiate block `name` (recursively, if it declares `subblocks`).

    Composition model adopted from aeCAD's netlist DSL (evaluated 2026-08-01,
    knowledge/auto-placement-research.md): a block's `ports` is its iface; a
    parent block instantiates children as `subblocks` entries and wires them
    by mapping child ports onto its own nets/ports. Merged result is one flat
    plan fragment (blocks + nets) plus combined sourcing/unresolved lists.
    """
    block = blocks.get(name)
    if not block:
        sys.exit(f"no block named '{name}'")
    if name in _stack:
        sys.exit(f"subblock cycle: {' -> '.join(_stack + (name,))}")

    declared_ports = block.get("ports", {})
    for port in port_map:
        if port not in declared_ports:
            sys.exit(f"{name}: unknown port '{port}' "
                     f"(has: {', '.join(declared_ports)})")
    param_values = {}
    for pname, spec in block.get("parameters", {}).items():
        value = params.get(pname, spec.get("nominal"))
        if pname in params:
            if not spec.get("allow_recalc", False):
                sys.exit(f"{name}: parameter '{pname}' does not allow recalc")
            lo, hi = spec.get("min"), spec.get("max")
            if lo is not None and value < lo or hi is not None and value > hi:
                sys.exit(f"{name}: {pname}={value} outside [{lo}, {hi}]")
        param_values[f"PARAM_{pname}"] = value
    for pname in params:
        if pname not in block.get("parameters", {}):
            sys.exit(f"{name}: unknown parameter '{pname}'")

    # component values as variables (R1_value style and bare R1)
    values = dict(block.get("values", {}))
    for cid, vtext in values.items():
        num = parse_value(vtext)
        if num is not None:
            param_values[cid] = num
            param_values[f"{cid}_value"] = num

    # ---- recalc
    notes = []
    sourcing = []
    changed = {}
    for rule in block.get("recalc", []):
        cid = rule["component"]
        result = safe_eval(rule["formula"], param_values)
        if result <= 0:
            sys.exit(f"{name}: recalc for {cid} produced non-positive "
                     f"value {result}")
        new_value = format_value(result, rule.get("unit", ""))
        if params:  # only mark changed when caller actually recalculated
            changed[cid] = new_value
            sourcing.append({
                "component": prefix + cid,
                "old_value": values.get(cid),
                "new_value": new_value,
                "lcsc_query": rule.get("lcsc_query", "")
                              .replace("{value}", new_value),
            })

    # ---- net name resolution (this block's frame)
    def resolve_net(net_name):
        m = re.fullmatch(r"\{PORT_(\w+)\}", net_name)
        if not m:
            return (prefix + net_name
                    if prefix and net_name not in ("GND",) else net_name)
        port = m.group(1)
        if port in port_map:
            return port_map[port]
        return f"NC_{name.replace('-', '_')}_{port}"

    plan = json.loads(json.dumps(block.get("plan", {})))  # deep copy
    for blk in plan.get("blocks", []):
        blk["name"] = prefix + blk["name"]
        for part in blk.get("parts", []):
            bare_id = part["id"]
            part["id"] = prefix + bare_id
            if bare_id in changed:
                part["value"] = changed[bare_id]
                if "{value}" in part.get("search_query", ""):
                    part["search_query"] = part["search_query"] \
                        .replace("{value}", changed[bare_id])
    for net in plan.get("nets", []):
        net["name"] = resolve_net(net["name"])
        net["pins"] = [prefix + pin for pin in net.get("pins", [])]

    # ---- subblocks: instantiate children, wire through THIS block's frame
    plan.setdefault("blocks", [])
    plan.setdefault("nets", [])
    for sub in block.get("subblocks", []):
        sub_id = sub.get("id") or sub["use"].replace("-", "_")
        sub_prefix = prefix + sub.get("prefix", sub_id + "_")
        sub_map = {port: resolve_net(target)
                   for port, target in sub.get("map", {}).items()}
        child = build_instance(blocks, sub["use"], sub_map,
                               sub.get("params", {}), sub_prefix,
                               _stack + (name,))
        plan["blocks"] += child["plan_fragment"].get("blocks", [])
        # merge nets by final name so parent + child pins on a shared net
        # end up in ONE net entry
        by_name = {n["name"]: n for n in plan["nets"]}
        for cn in child["plan_fragment"].get("nets", []):
            if cn["name"] in by_name:
                by_name[cn["name"]]["pins"] = list(dict.fromkeys(
                    by_name[cn["name"]].get("pins", []) + cn.get("pins", [])))
            else:
                plan["nets"].append(cn)
        sourcing += child["sourcing"]
        notes += [f"[{sub['use']}] {n}" for n in child["notes"]
                  if not n.startswith("resolve lcsc")]

    unresolved = [p["id"]
                  for blk in plan.get("blocks", [])
                  for p in blk.get("parts", [])
                  if not p.get("lcsc")]
    nc_nets = [n["name"] for n in plan.get("nets", [])
               if n["name"].startswith("NC_")]
    if nc_nets:
        notes.append(f"unconnected ports got NC nets: {', '.join(nc_nets)}")
    if unresolved:
        notes.append("resolve lcsc for these parts via jlcpcb-parts MCP / "
                     "lib_Device BEFORE schlayout: " + ", ".join(unresolved))
    if sourcing:
        notes.append("recalculated components need re-sourcing "
                     "(see 'sourcing')")

    return {
        "block": name,
        "provenance": block.get("provenance", ""),
        "parameters_used": {k.replace("PARAM_", ""): v
                            for k, v in param_values.items()
                            if k.startswith("PARAM_")},
        "plan_fragment": plan,
        "sourcing": sourcing,
        "resolve_before_layout": unresolved,
        "notes": notes,
    }


def cmd_instantiate(blocks, args):
    port_map = {}
    for pair in (args.map or "").split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            port_map[k.strip()] = v.strip()
    params = {}
    for pair in (args.param or "").split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            params[k.strip()] = float(v)
    print(json.dumps(build_instance(blocks, args.name, port_map, params,
                                    args.prefix), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_search = sub.add_parser("search")
    p_search.add_argument("query")
    p_show = sub.add_parser("show")
    p_show.add_argument("name")
    p_inst = sub.add_parser("instantiate")
    p_inst.add_argument("name")
    p_inst.add_argument("--map", default="", help="PORT=NET,PORT=NET")
    p_inst.add_argument("--param", default="", help="NAME=VALUE,NAME=VALUE")
    p_inst.add_argument("--prefix", default="", help="prefix for part ids/nets")
    args = parser.parse_args()

    blocks = load_blocks()
    if not blocks and args.cmd != "list":
        sys.exit(f"no blocks found in {BLOCKS_DIR}")
    {"list": cmd_list, "search": cmd_search,
     "show": cmd_show, "instantiate": cmd_instantiate}[args.cmd](blocks, args)


if __name__ == "__main__":
    main()
