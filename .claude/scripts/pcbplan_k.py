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


def pin_dealer(part):
    """Hand out the part's pins on a net, one per caller, in pin order.

    A rail arrives on many pins by design -- one per supply domain -- and the datasheet wants a
    capacitor at each. Taking the first pin every time put twelve of the RP2350's caps on pin 1.
    Pin order is the package's own order, so dealing round it spreads the decoupling around the
    part instead of piling it on one corner.
    """
    by_net = defaultdict(list)
    for pin, net in (part.get("nets") or {}).items():
        by_net[net].append(pin)

    def key(q):
        head = "".join(c for c in q if c.isdigit())
        return (int(head) if head else 0, q)
    for net in by_net:
        by_net[net].sort(key=key)
    turn = defaultdict(int)

    def deal(net):
        pins = by_net.get(net)
        if not pins:
            return None
        pin = pins[turn[net] % len(pins)]
        turn[net] += 1
        return pin
    return deal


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

    _DEALERS.clear()
    by_block: dict[str, list[dict]] = defaultdict(list)
    for p in ir["parts"]:
        by_block[p.get("block") or "misc"].append(p)
    blocks = []
    audit = []
    for name, parts in by_block.items():
        anchor = max(parts, key=lambda p: (len(p.get("nets") or {}), p["id"]))
        deal = pin_dealer(anchor)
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
                    served = f"{anchor['id']}.{deal(net)}"
                    break
            entry = {"id": p["id"]}
            if not served:
                # a member that shares only a RAIL with the anchor still belongs beside it (the
                # input connector next to the choke, the bulk cap next to the TVS); left in
                # place it kept whatever the seed had, once stacked on the choke (98 mm2 overlap)
                shared = [n for n in (p.get("nets") or {}).values() if n in a_pins_by_net]
                if shared:
                    served = f"{anchor['id']}.{deal(shared[0])}"
                    audit.append(f"{name}: {p['id']} serves the anchor's rail pin {served} (shares only {shared})")
                else:
                    audit.append(f"{name}: {p['id']} is a bus member (shares no net with {anchor['id']})")
            if served:
                entry["serves"] = served
            members.append(entry)
        entry_b = {"name": name, "anchor": anchor["id"], "parts": members}
        # carry the schematic's GROUP through to the placement plan. Without this the
        # group would exist only on the sheet and pcbcompose would scatter the members
        # -- the failure mode the placement_groups declaration already demonstrated.
        grp = next((f.get("group") for f in (ir.get("frames") or [])
                    if f["name"] == name and f.get("group")), None)
        if grp:
            entry_b["group"] = grp
        blocks.append(entry_b)
    flow_and_edges(blocks, by_block, nc, rails, audit)
    distribute_decoupling(blocks, by_block, rails, plane, audit)
    return to_designators({
        "_doc": f"DRAFT pcbplan for {board}, derived by pcbplan_k.py from ir.json: one block per schematic block, "
                f"anchor = the member with the most netted pins, serves = the anchor pin on the first SIGNAL net "
                f"a satellite shares with it. Refine by hand (zones, template args, anchors on the edge) and set "
                f"_edited: true so the generator never overwrites it.",
        "_edited": False,
        "board": board,
        "clearance_mm": clearance,
        "blocks": blocks,
        "_serves_audit": audit,
    }, bd)


def to_designators(d: dict, bd) -> dict:
    """Rewrite every plan id in the draft as the DESIGNATOR the board actually carries.

    pcbplan.json is consumed only by board-side tools, all of which address parts by designator.
    On a `semantic` board this is the identity map; on a `numbered` one it is the difference
    between a placement and `'C_IO1' is not on the board`. annotation.json is the permanent
    record (schannotate_k never reassigns a designator), so an id missing from it is a real
    inconsistency and is left alone rather than guessed at -- servescheck will name it.
    """
    ann_p = bd / "annotation.json"
    if not ann_p.exists():
        return d
    ann = json.loads(ann_p.read_text(encoding="utf-8"))
    ref = {k: v["ref"] for k, v in (ann.get("parts") or {}).items() if v.get("ref")}
    if not ref or all(k == v for k, v in ref.items()):
        return d                                    # semantic board: nothing to rewrite

    def one(i):
        return ref.get(i, i)

    def pinned(spec):
        """`<id>.<pin>` -- the pin half is already a NUMBER in ir.json, only the id moves."""
        i, dot, pin = str(spec).partition(".")
        return one(i) + dot + pin if dot else one(i)

    for b in d["blocks"]:
        b["anchor"] = one(b["anchor"])
        for q in b["parts"]:
            q["id"] = one(q["id"])
            for key in ("serves", "attach"):
                if q.get(key):
                    q[key] = pinned(q[key])
        for key in ("attach", "align_to"):
            if b.get(key):
                b[key] = pinned(b[key])
    d["_ids"] = "designators (annotation.json), not plan ids"
    return d


def flow_and_edges(blocks: list, by_block: dict, nc: dict, rails: set, audit: list) -> None:
    """POWER FLOW and CONNECTOR EDGES, read off the netlist so the floorplan reads like the
    circuit: the input connector's block is rank 0, every block sharing a power-class net with
    a ranked block is one rank further, the output connector's block closes the chain; ties
    inside a rank are broken by distance to the output (loads before their decoupling). The
    input connector is pinned to the W edge, the output to E, other connectors to S."""
    cls = {n: c for c in (nc.get("classes") or []) for n in (c.get("nets") or [])}
    power = {n for n, c in cls.items() if float(c.get("width_mm") or 0) >= 1.0}
    planes = set((nc.get("plane") or {}).get("nets") or [])
    bnets = {b["name"]: {net for p in by_block[b["name"]] for net in (p.get("nets") or {}).values()} for b in blocks}
    conns = [(b["name"], p["id"]) for b in blocks for p in by_block[b["name"]] if p["id"].startswith("J")]
    if not conns:
        return
    # the input connector carries the widest / rawest power net; the output the phase-like nets
    def power_score(bn):
        return sum(float(cls[n].get("width_mm") or 0) for n in bnets[bn] if n in cls)
    conn_blocks = [c[0] for c in conns]
    src = max(conn_blocks, key=lambda bn: (len(bnets[bn] & power), power_score(bn)))
    others = [bn for bn in conn_blocks if bn != src]
    dst = max(others, key=lambda bn: (len(bnets[bn] & power), power_score(bn))) if others else None
    def bfs(start):
        rank = {start: 0}; frontier = [start]
        while frontier:
            nxt = []
            for bn in frontier:
                for bn2 in bnets:
                    if bn2 in rank:
                        continue
                    shared = (bnets[bn] & bnets[bn2] & power) - planes
                    if shared:
                        rank[bn2] = rank[bn] + 1; nxt.append(bn2)
            frontier = nxt
        return rank
    r_in = bfs(src)
    r_out = bfs(dst) if dst else {}
    maxr = max(r_in.values()) if r_in else 0
    for b in blocks:
        bn = b["name"]
        if bn in r_in:
            b["flow"] = r_in[bn] + (0.4 if r_out.get(bn, 0) > 1 and bn != src else 0.0)   # decoupling-only blocks after their loads
        else:
            b["flow"] = maxr + 1  # signal-only blocks come last
        if bn == src:
            b["edge"] = "W"
        elif bn == dst:
            b["edge"] = "E"
        elif bn in conn_blocks:
            b["edge"] = "S"
    audit.append(f"flow: {src} (W) -> ... -> {dst} (E); ranks " + ", ".join(f"{b['name'][:18]}={b['flow']}" for b in sorted(blocks, key=lambda b: b['flow'])))


_DEALERS: dict = {}


def _dealer_for(owner, anchor):
    """One dealer per owning block, so every cap the block adopts advances the same round robin."""
    key = id(owner)
    if key not in _DEALERS:
        _DEALERS[key] = pin_dealer(anchor)
    return _DEALERS[key]


def distribute_decoupling(blocks: list, by_block: dict, rails: set, plane: set, audit: list) -> None:
    """A block that is ONLY rail-to-plane capacitors (n600 'bus decoupling (hot loop)': six caps
    on VBB/GND) belongs at its LOADS, not in a block of its own: each cap is handed to a block
    whose anchor draws that rail (most rail pads first, round robin) with `serves` = the anchor
    pin on the rail, so pcblayout places it at the FET/IC pin and pcbopt's decap term holds it."""
    for b in list(blocks):
        parts = by_block[b["name"]]
        caps = []
        for p in parts:
            nets = list((p.get("nets") or {}).values())
            if not (p["id"].upper().startswith("C") and len(nets) == 2 and any(n in plane for n in nets)):
                caps = []; break
            rail = next(n for n in nets if n not in plane)
            caps.append((p, rail))
        if not caps or len(caps) < 2:
            continue
        rail_of = {}
        for p, rail in caps:
            rail_of.setdefault(rail, []).append(p)
        moved = 0
        # "<X> decoupling" next to a block "<X> controller": those caps are that IC's own --
        # merge them into its block (serving its rail pin), never scatter them to the bus loads
        stem = b["name"].split()[0].lower()
        owner = next((b2 for b2 in blocks if b2 is not b and b2["name"].split()[0].lower() == stem
                      and b2["anchor"].upper().startswith("U")), None)   # an IC's own decoupling only
        if owner is not None:
            anchor = next(q for q in by_block[owner["name"]] if q["id"] == owner["anchor"])
            deal = _dealer_for(owner, anchor)
            for p, rail in caps:
                pin = deal(rail)
                owner["parts"].append({"id": p["id"], **({"serves": f"{anchor['id']}.{pin}"} if pin else {})})
                by_block[owner["name"]].append(p)
                moved += 1
            b["parts"] = []
            audit.append(f"{b['name']}: {moved} cap(s) merged into {owner['name']} (same stem)")
            blocks.remove(b)
            continue
        for rail, cps in rail_of.items():
            hosts = []
            for b2 in blocks:
                if b2 is b or b2.get("edge"):          # a connector block is never a load
                    continue
                # the LOAD is whichever member of the block draws the rail on the most pins (a
                # half-bridge's anchor is the low-side FET; VBB is on the HIGH side's drain)
                best = None
                for q in by_block[b2["name"]]:
                    if q["id"].startswith("J") or len(q.get("nets") or {}) < 3:
                        continue
                    pins = [pin for pin, net in (q.get("nets") or {}).items() if net == rail]
                    if pins and (best is None or len(pins) > best[0]):
                        best = (len(pins), q["id"], pins[0])
                if best:
                    hosts.append((best[0], -float(b2.get("flow", 0)), b2, best[1], best[2]))
            if not hosts:
                continue
            hosts.sort(key=lambda h: (-h[0], h[1]))
            # the loads that draw the rail on several pads (a FET drain, a module) take the caps;
            # a single-pin consumer (a pull-up, a connector pin) only when nothing else exists
            top = [h for h in hosts if h[0] >= 2] or hosts[:1]
            top = top[:max(1, min(len(cps), len(top)))]
            for i, p in enumerate(cps):
                _n, _f, host, member, pin = top[i % len(top)]
                host["parts"].append({"id": p["id"], "serves": f"{member}.{pin}"})
                by_block[host["name"]].append(p)
                moved += 1
        if moved:
            b["parts"] = [e for e in b["parts"] if not any(e["id"] == p["id"] for p, _r in caps)]
            audit.append(f"{b['name']}: {moved} decoupling cap(s) distributed to their loads")
            if not b["parts"] and all(p["id"] == b["anchor"] or any(p["id"] == q["id"] for q, _r in caps) for p in parts):
                blocks.remove(b)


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
