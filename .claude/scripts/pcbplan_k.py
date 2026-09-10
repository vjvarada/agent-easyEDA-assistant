#!/usr/bin/env python3
"""pcbplan_k.py -- draft the coordinate-free `boards/<b>/pcbplan.json` that `pcblayout` and
`pcbfloor` consume, derived from what the schematic plan already says.

    python pcbplan_k.py --board <b>            # print the draft
    python pcbplan_k.py --board <b> --write    # write boards/<b>/pcbplan.json (refuses to
                                               # overwrite a hand-edited one without --force)

Derivation (from `ir.json`, which carries every part's block and pin->net map, and the IR's
`auto_flags` that say which nets are Power/Ground):
  * one block per schematic block; its ANCHOR is the member with the most netted pins (the
    IC / connector / module the satellites exist for);
  * every other member gets `serves: "<ANCHOR>.<pin>"` when it shares a SIGNAL net with the
    anchor (the anchor pin on that net). Members that only share rails with the anchor
    (decoupling, bulk caps) stay BUS members -- `pcblayout` places those by the rail pin they
    are nearest to, and `decappull` assigns them per datasheet pin later;
  * `clearance_mm` = 2 x the IPC courtyard margin (0.5) rounded up to the netclasses.json
    copper-zone clearance when that is larger.

This is a DRAFT: the LLM/human owns `pcbplan.json` (knowledge/pcb-placement-pipeline.md Part 2)
and refines `serves`, anchors, zones and template args; the generator only removes the
blank-page cost and never overwrites a file that carries `_edited: true`.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def draft(board: str) -> dict:
    bd = kicadlib.board_dir(board)
    ir = json.loads((bd / "ir.json").read_text(encoding="utf-8"))
    flags = ir.get("auto_flags") or {}
    rails = {n for n, k in flags.items() if k in ("Power", "Ground")}
    nc_p = bd / "netclasses.json"
    nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p.exists() else {}
    plane = set((nc.get("plane") or {}).get("nets") or [])
    rails |= plane
    clearance = max(0.5, float((nc.get("drc_matrix_mm") or {}).get("copper_zone", 0.0)))

    by_block: dict[str, list[dict]] = defaultdict(list)
    for p in ir["parts"]:
        by_block[p.get("block") or "misc"].append(p)
    blocks = []
    audit = []
    for name, parts in by_block.items():
        anchor = max(parts, key=lambda p: (len(p.get("nets") or {}), p["id"]))
        a_pins_by_net: dict[str, str] = {}
        for pin, net in (anchor.get("nets") or {}).items():
            a_pins_by_net.setdefault(net, pin)
        members = []
        for p in parts:
            if p is anchor:
                continue
            served = None
            for pin, net in (p.get("nets") or {}).items():
                if net in rails:
                    continue
                if net in a_pins_by_net:
                    served = f"{anchor['id']}.{a_pins_by_net[net]}"
                    break
            entry = {"id": p["id"]}
            if served:
                entry["serves"] = served
            else:
                shared = [n for n in (p.get("nets") or {}).values() if n in a_pins_by_net]
                audit.append(f"{name}: {p['id']} is a bus member (shares {shared or 'no net'} with {anchor['id']})")
            members.append(entry)
        blocks.append({"name": name, "anchor": anchor["id"], "parts": members})
    return {
        "_doc": f"DRAFT pcbplan for {board}, derived by pcbplan_k.py from ir.json: one block per schematic block, "
                f"anchor = the member with the most netted pins, serves = the anchor pin on the first SIGNAL net "
                f"a satellite shares with it. Refine by hand (zones, template args, anchors on the edge) and set "
                f"_edited: true so the generator never overwrites it.",
        "_edited": False,
        "board": board,
        "clearance_mm": clearance,
        "blocks": blocks,
        "_serves_audit": audit,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    out = kicadlib.board_dir(a.board) / "pcbplan.json"
    d = draft(a.board)
    n_serve = sum(1 for b in d["blocks"] for p in b["parts"] if p.get("serves"))
    n_bus = sum(1 for b in d["blocks"] for p in b["parts"] if not p.get("serves"))
    print(f"{len(d['blocks'])} block(s), {n_serve} served satellite(s), {n_bus} bus member(s); clearance {d['clearance_mm']} mm")
    for b in d["blocks"]:
        print(f"  {b['name'][:40]:40s} anchor {b['anchor']:6s} " + ", ".join(f"{p['id']}{'->' + p['serves'] if p.get('serves') else ''}" for p in b["parts"]))
    if not a.write:
        print("(--write to save)")
        return 0
    if out.exists():
        old = json.loads(out.read_text(encoding="utf-8"))
        if old.get("_edited") and not a.force:
            sys.exit(f"{out} is hand-edited (_edited: true); use --force to overwrite")
    out.write_text(json.dumps(d, indent=1), encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
