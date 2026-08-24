#!/usr/bin/env python3
"""decappull.py -- pull each decoupling cap to the SPECIFIC pin it serves.

The distinction that makes this different from placescore's decoupling metric:
placescore asks "is this cap near ANY pin of its IC on that rail?", which a
shared rail answers trivially. A datasheet asks something stricter -- 100nF
close to *the ADC_AVDD pin*, 100nF close to *the USB_OTP_VDD pin* -- and on a
part where IOVDD, QSPI_IOVDD, USB_OTP_VDD, ADC_AVDD and VREG_VIN all sit on one
+3V3 net, a per-net check passes while five of the six caps are on the wrong
side of the package. The pin assignment must come from the datasheet pin table
(knowledge/component-layout-rules.json `pin_map`), never from the net.

Given {cap: pin} it moves each cap toward its pin, stopping at the closest
legal position: courtyard-clear of everything, on the 5 mil grid, orientation
and live-pad-inboard sense preserved (the edge convention -- see
knowledge/pcb-placement-pipeline.md 1.7). Locked parts never move and remain
obstacles; each accepted move becomes an obstacle for the next, so the caps
cannot all crowd the same pocket.

Usage:
    decappull.py <snapshot.json> --hub U1 --assign "C_AVD:44,C_OTP:53" \
                 [--target 2.0] -o plan.json
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import placescore as ps                                        # noqa: E402
from shapely.affinity import translate                         # noqa: E402
from shapely.strtree import STRtree                            # noqa: E402

GRID = 5 * 0.0254


def snapg(v):
    return round(v / GRID) * GRID


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("snapshot")
    ap.add_argument("--hub", required=True)
    ap.add_argument("--assign",
                    help="CAP:PIN,CAP:PIN -- from the datasheet pin_map")
    ap.add_argument("--auto", metavar="PINS",
                    help="comma-separated supply PIN numbers; solve the optimal "
                         "cap->pin assignment instead of declaring it. Needed "
                         "because a hand assignment over-subscribes: three "
                         "west-edge caps all sat nearest one IOVDD pin while "
                         "another had none, so every cap read 'close to a pin' "
                         "and one pin was bare.")
    ap.add_argument("--target", type=float, default=2.0)
    ap.add_argument("--radius", type=float, default=3.2,
                    help="mm of search reach. Two caps that must SWAP sit "
                         "further apart than either needs to travel alone, so "
                         "the default reach deadlocks a swap -- widen it.")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args()

    snap = json.loads(pathlib.Path(a.snapshot).read_text(encoding="utf-8"))
    comps = {c["des"]: c for c in snap["components"]}
    hub = comps[a.hub]
    pins = {str(p["n"]): p for p in hub["pads"]}

    cys, _s = ps.courtyards(snap, 0.25)
    shapes, _n = ps.keepout_shapes(snap, 0.25, cys)

    def nets_of(des):
        return {p.get("net") for p in comps[des]["pads"] if p.get("net")}

    assign = {}
    if a.auto:
        from scipy.optimize import linear_sum_assignment
        import numpy as np
        want = [s.strip() for s in a.auto.split(",") if s.strip() in pins]
        nets = {pins[q].get("net") for q in want}
        caps = [d for d, c2 in comps.items()
                if len(c2["pads"]) == 2 and d.startswith("C")
                and not c2.get("lock")
                and (nets_of(d) & nets) and "GND" in nets_of(d)]
        if not caps:
            sys.exit("--auto: no candidate caps on " + ",".join(sorted(nets)))
        # NET COMPATIBILITY IS A HARD CONSTRAINT, not a cost. The first version
        # fell back to "any non-GND pad" when a cap had no pad on the pin's net,
        # and the optimiser then assigned C_IO4 (+3V3) to pin 23 (+1V1) because
        # the geometry was convenient. A cap cannot decouple a rail it is not
        # connected to: that pairing is INFEASIBLE, not merely expensive.
        INF = 1e6
        cost = np.full((len(caps), len(want)), INF)
        for i, d in enumerate(caps):
            for j, q in enumerate(want):
                tn = pins[q].get("net")
                lv = [p["at_mm"] for p in comps[d]["pads"]
                      if p.get("net") == tn]
                if not lv:
                    continue
                cost[i, j] = min(math.dist(p, pins[q]["at_mm"]) for p in lv)
        ri, ci = linear_sum_assignment(cost)
        infeasible = []
        for i, j in zip(ri, ci):
            if cost[i, j] >= INF:      # forced pairing, no shared net
                infeasible.append(want[j])
                continue
            assign[caps[i]] = want[j]
        if infeasible:
            print("  --auto: no net-compatible cap available for pin(s) "
                  + ", ".join(sorted(infeasible))
                  + " -- reported, not force-fitted")
        print(f"  --auto: {len(caps)} cap(s) over {len(want)} supply pin(s); "
              f"optimal assignment total {cost[ri, ci].sum():.2f} mm\n")
    else:
        if not a.assign:
            sys.exit("pass --assign or --auto")
        for tok in a.assign.split(","):
            d, pin = tok.split(":")
            assign[d.strip()] = pin.strip()

    moves, report = {}, []
    # Worst offender first: it has the fewest legal options, and letting a
    # cap that is already close grab the pocket first would strand it.
    def cur_gap(des):
        c = comps.get(des)
        pin = assign[des]
        if not c or pin not in pins:
            return -1.0
        t = pins[pin]["at_mm"]
        tnet = pins[pin].get("net")
        lv = [p for p in c["pads"] if p.get("net") == tnet] or \
             [p for p in c["pads"] if p.get("net") != "GND"]
        return min(math.dist(p["at_mm"], t) for p in lv) if lv else -1.0

    for des in sorted(assign, key=lambda d: -cur_gap(d)):
        pin = assign[des]
        if des not in comps:
            report.append((des, None, None, "not on board"))
            continue
        if comps[des].get("lock"):
            report.append((des, None, None, "LOCKED -- skipped"))
            continue
        if pin not in pins:
            report.append((des, None, None, f"hub has no pin {pin}"))
            continue
        c = comps[des]
        target = pins[pin]["at_mm"]
        tnet = pins[pin].get("net")
        live = [p for p in c["pads"] if p.get("net") == tnet] or \
               [p for p in c["pads"] if p.get("net") != "GND"]
        if not live:
            report.append((des, None, None, "no live pad"))
            continue
        d0 = min(math.dist(p["at_mm"], target) for p in live)

        # A part that is ITSELF awaiting reassignment must not obstruct this
        # one: two caps that need to SWAP each sit on the other's target, so
        # treating a not-yet-moved assignee as a fixed obstacle deadlocks the
        # permutation (C_DV2 reached 3.24 mm of a 2.0 target, C_DV3 5.03).
        # Pending assignees are dropped; placed ones re-enter at their NEW spot;
        # the whole set is re-checked for overlap afterwards regardless.
        pending = {d for d in assign if d not in moves and d != des}
        others = {k: v for k, v in shapes.items()
                  if k != des and k not in pending}
        for k, off in moves.items():
            others[k] = translate(shapes[k], xoff=off[0], yoff=off[1])
        keys = list(others)
        tree = STRtree([others[k] for k in keys])
        geoms = tree.geometries

        best = None
        R = int(a.radius / GRID)
        for i in range(-R, R + 1):
            for j in range(-R, R + 1):
                off = (i * GRID, j * GRID)
                dd = min(math.dist((p["at_mm"][0] + off[0],
                                    p["at_mm"][1] + off[1]), target)
                         for p in live)
                if best is not None and dd >= best[0]:
                    continue
                g = translate(shapes[des], xoff=off[0], yoff=off[1])
                if any(g.intersects(geoms.take(k)) for k in tree.query(g)):
                    continue
                best = (dd, off)
        if best is None or best[0] >= d0 - 1e-9:
            report.append((des, d0, d0, "no closer legal spot"))
            continue
        moves[des] = best[1]
        report.append((des, d0, best[0],
                       "OK" if best[0] <= a.target else "closer, still over"))

    # ---- REPAIR PASS -------------------------------------------------------
    # Dropping pending assignees from the obstacle set is what lets a swap
    # resolve, and it is also what lets two caps land on each other: each was
    # solved against a board where the other had not moved yet. The comment
    # above promised a re-check; without this loop it was only a promise, and
    # the run produced five fresh courtyard overlaps while reporting every cap
    # "OK". A claim in a comment is not a check.
    def placed(des):
        off = moves.get(des, (0.0, 0.0))
        return translate(shapes[des], xoff=off[0], yoff=off[1])

    for _ in range(12):
        clash = []
        names = list(shapes)
        for i, x in enumerate(names):
            gx = placed(x)
            for y in names[i + 1:]:
                if x not in moves and y not in moves:
                    continue                      # pre-existing, not ours
                gy = placed(y)
                if gx.intersects(gy) and gx.intersection(gy).area > 1e-9:
                    clash.append((x, y))
        if not clash:
            break
        # re-solve the offender that gained least, against the FULL board
        victims = {}
        for x, y in clash:
            for d in (x, y):
                if d in moves:
                    victims[d] = victims.get(d, 0) + 1
        if not victims:
            break
        worst = max(victims, key=lambda d: victims[d])
        pin = assign[worst]
        target = pins[pin]["at_mm"]
        tnet = pins[pin].get("net")
        live = [p for p in comps[worst]["pads"] if p.get("net") == tnet] or                [p for p in comps[worst]["pads"] if p.get("net") != "GND"]
        others = {k: placed(k) for k in shapes if k != worst}
        keys = list(others)
        tree = STRtree([others[k] for k in keys])
        geoms = tree.geometries
        best = None
        R = int(a.radius / GRID)
        for i in range(-R, R + 1):
            for j in range(-R, R + 1):
                off = (i * GRID, j * GRID)
                dd = min(math.dist((p["at_mm"][0] + off[0],
                                    p["at_mm"][1] + off[1]), target)
                         for p in live)
                if best is not None and dd >= best[0]:
                    continue
                g = translate(shapes[worst], xoff=off[0], yoff=off[1])
                if any(g.intersects(geoms.take(k)) for k in tree.query(g)):
                    continue
                best = (dd, off)
        if best is None:
            moves.pop(worst, None)                # give up: leave it put
            report = [(d, b, c2, "reverted (no legal spot after repair)")
                      if d == worst else (d, b, c2, w)
                      for d, b, c2, w in report]
        else:
            moves[worst] = best[1]
            report = [(d, b, best[0], "OK" if best[0] <= a.target
                       else "closer, still over") if d == worst
                      else (d, b, c2, w) for d, b, c2, w in report]

    # ---- STRICT GUARANTEE --------------------------------------------------
    # The repair loop re-solves one offender per round and is not guaranteed to
    # converge; it took five fresh overlaps down to two, and two is not zero.
    # This pass makes the tool's contract absolute: any move that still clashes
    # is REVERTED. Reverting is always safe because the input board had no
    # overlap among these parts, so the original position is known-legal. A
    # placement tool that improves a metric while adding a courtyard violation
    # has not improved anything.
    for _ in range(len(moves) + 1):
        offender = None
        for d in list(moves):
            g = placed(d)
            for k in shapes:
                if k == d:
                    continue
                gk = placed(k)
                if g.intersects(gk) and g.intersection(gk).area > 1e-9:
                    offender = d
                    break
            if offender:
                break
        if not offender:
            break
        moves.pop(offender, None)
        report = [(d, b, b, "REVERTED (would add a courtyard overlap)")
                  if d == offender else (d, b, c2, w)
                  for d, b, c2, w in report]

    print(f"hub {a.hub}: pulling {len(assign)} cap(s) to their datasheet pin "
          f"(target <= {a.target} mm, live pad to pin)\n")
    print(f"  {'cap':9} {'pin':4} {'before':>8} {'after':>8}   verdict")
    for des, d0, d1, why in report:
        b = f"{d0:.2f}" if d0 else "  -  "
        af = f"{d1:.2f}" if d1 else "  -  "
        print(f"  {des:9} {assign.get(des,'?'):4} {b:>8} {af:>8}   {why}")

    plan = {"name": f"{a.hub.lower()}-decap-pull",
            "_doc": f"Pull each {a.hub} decoupling cap to the SPECIFIC pin its "
                    f"datasheet names, per knowledge/component-layout-rules.json "
                    f"pin_map. Orientation and live-pad sense are preserved; "
                    f"only the offset changes.",
            "placements": [
                {"designator": d,
                 # EMIT EXACTLY WHAT WAS CHECKED. This used to re-snap here,
                 # and because a part's original position may itself be
                 # off-grid, snapg(origin + off) differed from the origin + off
                 # whose geometry passed the clash test -- by up to half a
                 # 5 mil step, which is enough to produce a real 0.03-0.05 mm2
                 # courtyard overlap out of a run that reported all clear. The
                 # candidate offsets are already grid-derived; a second snap on
                 # the way out only breaks the link between check and write.
                 "at": [round(comps[d]["at_mm"][0] + o[0], 4),
                        round(comps[d]["at_mm"][1] + o[1], 4)]}
                for d, o in sorted(moves.items())]}
    pathlib.Path(a.out).write_text(json.dumps(plan, indent=1), encoding="utf-8")
    print(f"\nwrote {a.out} ({len(moves)} move(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
