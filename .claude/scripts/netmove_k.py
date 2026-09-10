#!/usr/bin/env python3
"""netmove_k.py -- move a net from one pin of a part to another, in ONE guarded command, across
every place the assignment lives on a KiCad board: plan.json (the source of truth), ir.json
(recompiled), the sheet (regenerated with stable ids), and the placed board (synced in place,
its copper on the moved net ripped up for a re-route).

    python netmove_k.py --board <b> --move "CAM1_TRIG:U1.GPIO9->U1.GPIO25"        # dry run
    python netmove_k.py --board <b> --move "CAM1_TRIG:U1.9->U1.25" --apply         # pin numbers work too
    python netmove_k.py --board <b> --move "A:U1.3->U1.5" --move "B:U1.5->U1.3" --apply   # a swap

Refuses (before touching anything) when: the net is not in the plan, the source pin does not
carry it, the target pin already carries another net (endpoint-touch is a short), the sheet has
un-absorbed human edits (schsync_k), or the target pin name is not on the symbol. `--apply` then
runs: plan edit -> schlayout (KiCad cache) -> schgen_k -> pcbupdate_k --apply -> ripup_k --nets
<moved nets> -> DRC, and prints the four edits it made. Placement and locks are untouched
(pcbupdate_k never re-places); the moved nets need routing again (freeroute_k / kicadroute).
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

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def parse_move(s: str) -> tuple[str, str, str, str, str]:
    net, rest = s.split(":", 1)
    src, dst = rest.split("->")
    ref, spin = src.strip().split(".", 1)
    ref2, dpin = dst.strip().split(".", 1)
    if ref != ref2:
        sys.exit(f"{s}: a net moves between pins of the SAME part (got {ref} and {ref2})")
    return net.strip(), ref, spin.strip(), ref2, dpin.strip()


def symbol_pins(board: str, ref: str) -> dict[str, str]:
    """pin number -> pin name for a placed symbol, from the sheet's embedded library."""
    sch = kd.Sch(kicadlib.board_dir(board) / f"{board}.kicad_sch")
    libs = kd.first(sch.root, "lib_symbols")
    syms = {s[1]: s for s in kd.all_(libs, "symbol")} if libs is not None else {}
    for inst in sch.symbols():
        if (kd.prop(inst, "Reference") or "") != ref:
            continue
        lib_id = inst[1] if isinstance(inst[1], str) else str(kd.first(inst, "lib_id")[1])
        sym = syms.get(lib_id)
        return {p["number"]: p["name"] for p in kd.SymLib.pins(sym)} if sym is not None else {}
    return {}


def run(cmd: list[str], env: dict | None = None) -> int:
    print("$", " ".join(Path(c).name if os.sep in c else c for c in cmd))
    return subprocess.run(cmd, cwd=str(HERE.parents[1]), env={**os.environ, **(env or {})}).returncode


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--move", action="append", required=True)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    plan_p = bd / "plan.json"
    plan = json.loads(plan_p.read_text(encoding="utf-8"))
    nets = plan.get("nets")
    if not isinstance(nets, list):
        sys.exit("plan.json nets must be the list form [{name, pins:[REF.PIN]}]")
    by_name = {n["name"]: n for n in nets}
    moves = [parse_move(m) for m in a.move]
    edits = []
    for net, ref, spin, _r, dpin in moves:
        if net not in by_name:
            sys.exit(f"net {net!r} is not in plan.json")
        pins = symbol_pins(a.board, ref)
        name_to_num = {v: k for k, v in pins.items()}

        def canon(p):  # accept a number or a name; plan may hold either
            return p if p in pins else name_to_num.get(p, p)
        s_num, d_num = canon(spin), canon(dpin)
        if pins and d_num not in pins:
            sys.exit(f"{ref} has no pin {dpin!r} (numbers {sorted(pins)[:12]}...)")
        src_keys = {f"{ref}.{spin}", f"{ref}.{s_num}", f"{ref}.{pins.get(s_num, '')}"}
        if not (set(by_name[net]["pins"]) & src_keys):
            sys.exit(f"{net} is not on {ref}.{spin} in plan.json (pins: {by_name[net]['pins']})")
        dst_keys = {f"{ref}.{dpin}", f"{ref}.{d_num}", f"{ref}.{pins.get(d_num, '')}"}
        for other in nets:
            if other["name"] != net and set(other["pins"]) & dst_keys:
                sys.exit(f"REFUSED: {ref}.{dpin} already carries {other['name']} -- moving {net} onto it is a short")
        edits.append((net, ref, spin, s_num, dpin, d_num, src_keys, dst_keys))
    # sheet guard
    import schsync_k
    if (bd / "baseline.json").exists():
        ch = schsync_k.changes(a.board, schsync_k.pull(a.board))
        if ch["changes"]:
            sys.exit(f"REFUSED: {len(ch['changes'])} un-absorbed edit(s) on the sheet -- absorb them first (schlayout --absorb)")
    for net, ref, spin, s_num, dpin, d_num, _s, _d in edits:
        print(f"  plan.json    {net}: {ref}.{spin} -> {ref}.{dpin}" + (f"  (pin {s_num} -> {d_num})" if s_num != spin or d_num != dpin else ""))
    print("  ir.json      recompile (schlayout, KiCad cache)")
    print(f"  sheet        schgen_k --board {a.board} (stable ids, ERC, netlist == plan)")
    print(f"  board        pcbupdate_k --apply (pad nets only; placement/locks untouched), ripup_k --nets {','.join(sorted({e[0] for e in edits}))}")
    if not a.apply:
        print("dry run -- add --apply")
        return 0
    for net, ref, spin, s_num, dpin, d_num, src_keys, dst_keys in edits:
        n = by_name[net]
        n["pins"] = [p for p in n["pins"] if p not in src_keys]
        # keep the plan's own convention (name or number) for the new pin
        uses_names = any(not p.split(".", 1)[1].isdigit() for p in n["pins"] if "." in p)
        n["pins"].append(f"{ref}.{dpin if uses_names or not d_num else d_num}")
    plan_p.write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8")
    env = {"AGENT_CACHE_DIR": str(HERE / "cache-kicad")}
    if run([sys.executable, str(HERE / "schlayout.py"), str(plan_p), "-o", str(bd / "ir.json")], env):
        return 1
    if run([sys.executable, str(HERE / "schgen_k.py"), "--board", a.board], env):
        return 1
    if run([sys.executable, str(HERE / "pcbupdate_k.py"), "--board", a.board, "--apply"]):
        return 1
    moved = ",".join(sorted({e[0] for e in edits}))
    board_nets = set()
    pcb = kd.Pcb(bd / f"{a.board}.kicad_pcb")
    for node in kd.walk(pcb.root, "net"):
        r = kd._net_ref(node)
        if r and r[1]:
            board_nets.add(r[1])
    kn = ",".join(n if n in board_nets else ("/" + n if "/" + n in board_nets else n) for n in moved.split(","))
    run([sys.executable, str(HERE / "ripup_k.py"), "--board", a.board, "--nets", kn, "--apply"])
    return run([sys.executable, str(HERE / "kicadcli.py"), "drc", str(bd / f"{a.board}.kicad_pcb")])


if __name__ == "__main__":
    sys.exit(main())
