#!/usr/bin/env python3
"""ripup_k.py -- remove routed copper (segments, arcs, vias, and optionally zones) from a
`.kicad_pcb`, so a placement change can be followed by a clean re-route.

    python ripup_k.py --board <b>                       # dry run: what would go
    python ripup_k.py --board <b> --apply               # all unlocked segments/arcs/vias
    python ripup_k.py --board <b> --nets /TIM,VCC --apply
    python ripup_k.py --board <b> --classes SIGNAL --apply
    python ripup_k.py --board <b> --zones --apply       # also every zone (pours)

Locked copper is never removed (a lock is a human decision, same contract as pcbplace_k), and
the tool prints per-net counts so a rip-up of the wrong class is visible before --apply.
A placement move after routing leaves hundreds of clearance errors (n600: 556 after a
floorplan pass); the order is rip up -> place -> route, never place over copper.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

COPPER = ("segment", "arc", "via")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--nets", default="")
    ap.add_argument("--classes", default="")
    ap.add_argument("--zones", action="store_true")
    ap.add_argument("--auto-locked", action="store_true",
                    help="also remove copper the PIPELINE locked (autolayout's first-class pass; uuid = its own geometry); human locks are still kept")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    pcb_p = bd / f"{a.board}.kicad_pcb"
    pcb = kd.Pcb(pcb_p)
    want = {n for n in a.nets.split(",") if n}
    if a.classes:
        import kicadboard as kb
        assign = kb.netclass_assignments(bd / f"{a.board}.kicad_pro")   # {} when there is no project file
        cls = {c for c in a.classes.split(",") if c}
        want |= {n for n, c in assign.items() if c in cls}
    doomed, kept_locked = [], 0
    per_net: Counter = Counter()
    for n in pcb.root:
        if not isinstance(n, list):
            continue
        t = kd.tag(n)
        if t not in COPPER and not (a.zones and t == "zone"):
            continue
        ref = kd._net_ref(kd.first(n, "net"))
        net = ref[1] if ref else ""
        if want and net not in want:
            continue
        if kd.first(n, "locked") is not None:
            import kicadboard as kb
            if not (a.auto_locked and kb.is_auto_locked(n)):
                kept_locked += 1
                continue
        doomed.append(n)
        per_net[f"{t}:{net}"] += 1
    print(f"{'removing' if a.apply else 'would remove'} {len(doomed)} item(s); {kept_locked} locked item(s) kept")
    for k, c in sorted(per_net.items()):
        print(f"   {c:4} {k}")
    if not a.apply or not doomed:
        return 0
    for n in doomed:
        pcb.root.remove(n)
    pcb.save(pcb_p)
    print(f"wrote {pcb_p.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
