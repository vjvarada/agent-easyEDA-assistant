#!/usr/bin/env python3
"""pinswap.py -- which MCU pins to REASSIGN so the board becomes placeable.

The placement feedback loop the pipeline was missing. Moving components can
only do so much: on a hub MCU the tangle is often baked into the pin map, and
the cheapest fix is to change WHICH pin a signal lands on in the schematic --
free on any GPIO whose function is remappable (PIO, plain in/out, most chip
selects), which on an RP2040/RP2350 is nearly everything.

It reads the live board, works out where each of the hub's signals actually
needs to go (the centroid of that net's pads elsewhere on the board), and
solves an optimal assignment of signals to pins. The output is a list of
schematic changes with the wirelength each one buys.

  python pinswap.py --board <b> --ref U1
  python pinswap.py --board <b> --ref U1 --json
  python pinswap.py --board <b> --ref U1 --fixed XIN,XOUT,USB_DP,...

FIXED-FUNCTION PINS ARE NEVER PROPOSED. The default block list covers the pins
that are silicon-fixed on an RP2-series part -- oscillator, QSPI flash, USB,
SWD, RUN/reset, the switching regulator and every power/ground pin. Anything
else is only movable if its peripheral can be remapped there; this tool does
NOT know the per-peripheral GPIO tables, so treat grouped buses (I2C SDA/SCL
parity, hardware SPI, hardware UART) as REVIEW-BEFORE-APPLY and prefer the
swaps it finds among PIO / plain-GPIO signals.

This tool only RECOMMENDS. Applying means editing boards/<b>/plan.json and
regenerating the schematic, which is destructive -- see the skill gates.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import placescore as _ps  # noqa: E402
from edabridge import preflight  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PLANE_PADS = 40
# Silicon-fixed on RP2040 / RP2350: these nets can never move to another pin.
FIXED_NETS = {"XIN", "XOUT", "USB_DP", "USB_DM", "SWCLK", "SWDIO",
              "SYS_RST_N", "VREG_LX", "VREG_AVDD",
              "QSPI_SS", "QSPI_SCLK", "QSPI_SD0", "QSPI_SD1",
              "QSPI_SD2", "QSPI_SD3"}
# Bus signals whose pin choice is constrained by the peripheral's GPIO table
# (I2C parity, hardware SPI/UART bank). Reported separately, not mixed in.
CONSTRAINED_PREFIX = ("I2C", "SPI", "SD_", "JET_UART", "GNSS_TXD", "GNSS_RXD")


def load(board, src):
    if src:
        return json.loads(pathlib.Path(src).read_text(encoding="utf-8"))
    preflight()
    return _ps.read_live()


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--ref", default="U1", help="the hub component")
    ap.add_argument("--from", dest="src")
    ap.add_argument("--fixed", default="",
                    help="extra nets that must not move, comma separated")
    ap.add_argument("--include-constrained", action="store_true",
                    help="also allow bus signals (I2C/SPI/UART) to be swapped")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    snap = load(a.board, a.src)
    comps = {c["des"]: c for c in snap["components"]}
    if a.ref not in comps:
        sys.exit(f"{a.ref} not on the board")
    ref = comps[a.ref]

    # every net's pads elsewhere on the board -> where this signal wants to go
    elsewhere = collections.defaultdict(list)
    counts = collections.Counter()
    for c in snap["components"]:
        for p in c["pads"]:
            if not p["net"]:
                continue
            counts[p["net"]] += 1
            if c["des"] != a.ref:
                elsewhere[p["net"]].append(tuple(p["at_mm"]))
    planes = {n for n, k in counts.items() if k > PLANE_PADS}

    fixed = set(FIXED_NETS) | {s.strip() for s in a.fixed.split(",") if s.strip()}
    # A net landing on MORE THAN ONE pad of the hub is a supply rail, not a
    # signal: +1V1 sits on four RP2350 pins, +3V3 on nine. Reassigning one is
    # meaningless and the solver will happily do it (it did, proposing
    # "pin 40 CAN_RX -> +1V1") because a rail's centroid is conveniently
    # central. Rails are structural; only single-pad signals may move.
    on_ref = collections.Counter(p["net"] for p in ref["pads"] if p["net"])
    fixed |= {n for n, k in on_ref.items() if k > 1}
    fixed |= {n for n in on_ref if n.startswith(("+", "-")) or n in
              ("GND", "VBAT", "VBUS", "VSYS", "VDD", "VCC")}

    movable, held = [], []
    for p in ref["pads"]:
        net = p["net"]
        at = tuple(p["at_mm"])
        if not net or net in planes or net in fixed or net not in elsewhere:
            held.append((p["n"], net, at))
            continue
        tgt = (sum(q[0] for q in elsewhere[net]) / len(elsewhere[net]),
               sum(q[1] for q in elsewhere[net]) / len(elsewhere[net]))
        con = net.startswith(CONSTRAINED_PREFIX)
        if con and not a.include_constrained:
            held.append((p["n"], net, at))
            continue
        movable.append({"pin": p["n"], "net": net, "at": at, "target": tgt,
                        "constrained": con})

    if len(movable) < 2:
        print("nothing movable")
        return 0

    import numpy as np
    from scipy.optimize import linear_sum_assignment
    pins = [m["at"] for m in movable]
    tgts = [m["target"] for m in movable]
    cost = np.array([[math.dist(pin, t) for t in tgts] for pin in pins])
    row, col = linear_sum_assignment(cost)

    before = sum(math.dist(movable[i]["at"], movable[i]["target"])
                 for i in range(len(movable)))
    after = cost[row, col].sum()

    swaps = []
    for i, j in zip(row, col):
        if i == j:
            continue
        swaps.append({
            "pin": movable[i]["pin"],
            "now": movable[i]["net"],
            "becomes": movable[j]["net"],
            "gain_mm": round(math.dist(movable[i]["at"], movable[i]["target"])
                             - math.dist(movable[i]["at"],
                                         movable[j]["target"]), 2),
            "constrained": movable[j]["constrained"]})
    swaps.sort(key=lambda s: -s["gain_mm"])

    if a.json:
        print(json.dumps({"ref": a.ref, "before_mm": before, "after_mm": after,
                          "swaps": swaps}, indent=1))
        return 0

    print(f"pinswap -- {a.ref} on board {a.board}")
    print(f"  {len(ref['pads'])} pads, {len(movable)} freely remappable signals, "
          f"{len(held)} held (power/plane/fixed-function"
          f"{'' if a.include_constrained else '/bus'})")
    print(f"  pin-to-target distance: {before:.1f} mm  ->  {after:.1f} mm "
          f"({100*(before-after)/before:.0f}% shorter)\n")
    print(f"  {'pin':>4s}  {'currently':14s} -> {'reassign to':14s} {'gain':>8s}")
    for s in swaps:
        mark = " *" if s["constrained"] else ""
        print(f"  {s['pin']:>4s}  {s['now']:14s} -> {s['becomes']:14s} "
              f"{s['gain_mm']:7.2f} mm{mark}")
    print(f"\n  {len(swaps)} reassignment(s). '*' = peripheral-constrained, "
          f"check the GPIO table before applying.")
    print("\n  WORST-PLACED signals as they stand (distance pin -> where the "
          "net has to go):")
    worst = sorted(movable,
                   key=lambda m: -math.dist(m["at"], m["target"]))[:8]
    for m in worst:
        print(f"    pin {m['pin']:>3s} {m['net']:14s} "
              f"{math.dist(m['at'], m['target']):6.2f} mm")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
