#!/usr/bin/env python3
"""escapecheck.py -- is there room to ESCAPE from each IC's pins?

The question every other gate answers next to this one, but not this one:

  * placescore  -- do courtyards overlap? (a courtyard is an assembly keep-out,
                   not a routing obstacle: it carries the IPC margin, and a
                   trace is perfectly happy inside it)
  * routability -- does the open perimeter around a part have enough TOTAL
                   length for all its nets? An aggregate. A part can pass that
                   with 64% of its ring open and still have one pin walled in.
  * viaspace    -- how wide is the gap between this PAIR of parts, and can a
                   via drop there? Pairwise, and via-centric.

This one is per IC and per SECTOR: for each direction a pin has to leave in,
how much copper-to-copper room is there, measured in TRACES.

    trace_min   = w + 2*track_pad                one trace can pass
    trace_2     = 2w + track_track + 2*track_pad TWO traces can pass
    comfort     = 1.5 x trace_min                the practitioner's thumb rule

Measured on PAD COPPER, not courtyards. What blocks a trace is copper; the
courtyard's IPC excess is an assembly margin and the router may use it.

WHAT THIS MEASURES, AND WHAT IT DOES NOT. It measures the copper gap between
PAIRS of parts. That is not the same question as "can this pin escape" -- a
pin can be walled in by three neighbours that are each individually clear, and
a sealed pair can be entirely harmless where nothing needs to pass. Reported
counts carry that qualifier now; before 2026-08-24 the verdict read
"ok -- every IC ring admits at least one trace" and I quoted it as though it
settled pin escape. Pair it with routability.py (aggregate demand) and
viaspace.py (channel demand), and route the thing before believing any of us.

TWO RULES READ OFF A HUMAN PLACEMENT, 2026-08-24 (stratos2 U1, QFN-60 at
0.4 mm pitch). Both were invisible to every gate in this repo:

  RING CHANNEL CAPACITY. The ring gap is not a clearance to satisfy, it is a
  CHANNEL to size, and the unit is traces. The user pushed 13 of 18 U1
  satellites out by exactly one or two 5-mil grid steps (median +0.254 mm),
  moving the median gap 0.578 -> 0.859 mm. In traces that is 1.14 -> 1.69,
  and the sites admitting a SECOND trace went 5/17 -> 11/17. A one-trace ring
  is full as soon as one escape uses it; everything after that pays a via.
  So the target is trace_2, not trace_min, and a ring sitting between the two
  is reported as a capacity finding rather than passing silently.

  RETURN LANE. For a two-terminal part with BOTH ends on the hub's nets, the
  radial gap is a HUG on one end (correct -- that is the connection) and the
  other end's net still has to get back to the hub. It cannot go through the
  hug. It needs a LATERAL lane past the end of the part. stratos2's L_VREG
  carries +1V1 and VREG_LX, sits 0.338 mm off U1, and has 73% clear space at
  one end against 40% at the other -- the lane is deliberate and asymmetric.
  No gate here could state that: viaspace splits HUG/CHANNEL per PAIR, this
  is per PART and about one net's return path.

Usage:
    python .claude/scripts/escapecheck.py --board <b> [--from snap]
                                          [--comfort 1.5] [--min-pads 4]
                                          [--hub U1]
Exit 0 clean / 1 a pin sector admits no trace at all.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / ".claude" / "scripts"))
import placescore as ps                                       # noqa: E402
from shapely.geometry import box                              # noqa: E402
from shapely.ops import unary_union                           # noqa: E402


def pad_copper(comp):
    """Union of a part's pad rectangles. Rotation is already baked into the
    snapshot's pad coordinates, so this needs no transform of its own."""
    gs = []
    for p in comp["pads"]:
        w = p.get("w_mm") or 0.4
        h = p.get("h_mm") or 0.4
        x, y = p["at_mm"]
        gs.append(box(x - w / 2, y - h / 2, x + w / 2, y + h / 2))
    return unary_union(gs) if gs else None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--from", dest="src")
    ap.add_argument("--comfort", type=float, default=1.5,
                    help="multiple of trace_min that counts as comfortable")
    ap.add_argument("--min-pads", type=int, default=4,
                    help="pads a part needs before it counts as an IC")
    ap.add_argument("--hub", default="U1",
                    help="part whose satellite ring gets the capacity report")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.src:
        snap = json.loads(pathlib.Path(a.src).read_text(encoding="utf-8"))
    else:
        snap = ps.read_live()

    nc = json.loads((HERE / "boards" / a.board / "netclasses.json")
                    .read_text(encoding="utf-8"))
    m = nc["drc_matrix_mm"]
    w = nc.get("min_trace_mil", 8) * 0.0254
    trace_min = w + 2 * m["track_pad"]
    trace_2 = 2 * w + m["track_track"] + 2 * m["track_pad"]
    comfort = a.comfort * trace_min

    comps = {c["des"]: c for c in snap["components"]}
    cop = {d: pad_copper(c) for d, c in comps.items()}
    cop = {d: g for d, g in cop.items() if g is not None}

    # Channel demand -- imported, not re-derived. viaspace owns this model.
    import viaspace as vsp                                    # noqa: E402
    rats = vsp.ratsnest(snap)
    boxes = {}
    for d, g in cop.items():
        b = g.bounds
        boxes[d] = (b[0], b[1], b[2], b[3])
    nets_of = {d: {p.get("net") for p in c["pads"] if p.get("net")}
               for d, c in comps.items()}

    def demand_between(d1, d2):
        """How many OTHER nets' rat's-nest edges must cross this gap."""
        win = vsp.gap_window(boxes[d1], boxes[d2])
        own = nets_of[d1] | nets_of[d2]
        n = 0
        for net, p, q in rats:
            if net in own:
                continue
            if vsp.seg_hits_box(p, q, win):
                n += 1
        return n

    ics = [d for d, c in comps.items() if len(c["pads"]) >= a.min_pads]
    print(f"escapecheck -- board {a.board}")
    print(f"  min trace {w*1000:.0f} um, track-pad clearance "
          f"{m['track_pad']*1000:.0f} um")
    print(f"  ONE trace needs {trace_min:.3f} mm of copper-to-copper gap; "
          f"TWO need {trace_2:.3f} mm; comfortable = {a.comfort:g}x = "
          f"{comfort:.3f} mm")
    print(f"  {len(ics)} part(s) with >={a.min_pads} pads\n")

    rows, sealed_total, tight_total = [], 0, 0
    for d in ics:
        g = cop[d]
        near = []
        for o, go in cop.items():
            if o == d:
                continue
            gap = g.distance(go)
            if gap > comfort * 2:
                continue                       # not in this IC's ring at all
            near.append((gap, o))
        near.sort()
        # A gap between two parts that SHARE a net is not an obstacle: the
        # connection is made right there, and closing it is the whole point
        # (a decoupling cap hugging its pin, the buck inductor on the switch
        # node). Only a gap the router must push a FOREIGN net through can be
        # sealed. Same lesson viaspace.py encodes -- a narrow gap is a defect
        # only where something has to get through it.
        mynets = {p.get("net") for p in comps[d]["pads"] if p.get("net")}
        hug, sealed, tight = [], [], []
        for gp, o in near:
            onets = {p.get("net") for p in comps[o]["pads"] if p.get("net")}
            shares = bool(mynets & onets - {"GND"})
            if gp < trace_min:
                if shares:
                    hug.append((gp, o))
                else:
                    # ...and a seal is only a DEFECT where something has to
                    # get through it. Without this the gate FAILed the board
                    # on X1 <-> the IMU decaps (0.409 mm) -- which is the
                    # crystal's guard boundary, carries zero rat's-nest
                    # demand, and is correct work. Same qualifier viaspace
                    # already applies; the demand model is imported from it,
                    # not re-derived.
                    sealed.append((gp, o, demand_between(d, o)))
            elif gp < comfort:
                tight.append((gp, o))
        real = [s for s in sealed if s[2] > 0]
        sealed_total += len(real)
        tight_total += len(tight)
        rows.append((d, near, sealed, tight, hug, real))

    rows.sort(key=lambda r: (-len(r[5]), -len(r[3]),
                             r[1][0][0] if r[1] else 99))
    for d, near, sealed, tight, hug, real in rows:
        if not near:
            continue
        worst = near[0]
        tag = ("SEALED" if real else "tight" if tight else "ok")
        print(f"  {tag:6s} {d:9s} nearest {worst[1]:9s} {worst[0]:6.3f} mm "
              f"= {worst[0]/trace_min:4.2f} trace(s)   "
              f"[{len(real)} sealed, {len(tight)} tight, "
              f"{len(near)} neighbour(s) in ring]")
        for gp, o, dem in sealed:
            if dem:
                print(f"           SEALED  <-> {o:9s} {gp:6.3f} mm "
                      f"-- no trace can pass, and {dem} net(s) must")
            else:
                print(f"           narrow  <-> {o:9s} {gp:6.3f} mm "
                      f"-- no trace fits, but 0 nets need through (guard "
                      f"boundary, not a defect)")
        for gp, o in tight[:3]:
            print(f"           tight   <-> {o:9s} {gp:6.3f} mm "
                  f"= {gp/trace_min:4.2f} trace(s)")
        for gp, o in hug[:3]:
            print(f"           hug     <-> {o:9s} {gp:6.3f} mm "
                  f"-- shares a net; closing this gap is the point")

    narrow_nodemand = sum(len([s for s in r[2] if s[2] == 0]) for r in rows)
    print(f"\n  {sealed_total} sealed gap(s) WITH demand, {narrow_nodemand} "
          f"narrow with none, {tight_total} tight, across {len(ics)} part(s)")

    # ---- RING CHANNEL CAPACITY ------------------------------------------
    # The gap is a channel, and the unit is traces. A ring that admits one
    # trace is full after the first escape; the second one pays a via.
    cap = {"one": 0, "two": 0, "hug": 0, "gaps": []}
    hub = a.hub
    if hub in cop:
        hubnets = {p.get("net") for p in comps[hub]["pads"] if p.get("net")}
        for o, go in cop.items():
            if o == hub or len(comps[o]["pads"]) > 2:
                continue
            gp = cop[hub].distance(go)
            if gp > comfort * 2:
                continue
            onets = {p.get("net") for p in comps[o]["pads"] if p.get("net")}
            both = len([p for p in comps[o]["pads"]
                        if p.get("net") in hubnets
                        and p.get("net") != "GND"]) >= 2
            if gp < trace_min and (onets & hubnets - {"GND"}):
                cap["hug"] += 1
                continue
            cap["gaps"].append((gp, o, both))
            cap["two" if gp >= trace_2 else "one"] += 1
    if cap["gaps"]:
        gs = sorted(g[0] for g in cap["gaps"])
        med = gs[len(gs) // 2]
        n = len(gs)
        print(f"\n  RING CHANNEL -- {hub}, {n} two-pad satellite(s) "
              f"(+{cap['hug']} hugging a shared net)")
        print(f"     gap: min {gs[0]:.3f}  median {med:.3f}  max "
              f"{gs[-1]:.3f} mm   = {med/trace_min:.2f} trace(s) at the median")
        print(f"     admits TWO traces (>={trace_2:.3f} mm): "
              f"{cap['two']}/{n} site(s); only ONE: {cap['one']}/{n}")
        if cap["one"] > cap["two"]:
            print(f"     CAPACITY: the ring is mostly one trace wide -- the "
                  f"first escape fills it and the rest pay a via.")
            print(f"     Pushing the ring out by {trace_2-med:+.3f} mm "
                  f"({(trace_2-med)/0.0254:+.1f} mil) would open a second "
                  f"lane. Grid is 5 mil, so that is "
                  f"{max(1, round((trace_2-med)/0.127))} step(s).")
            for gp, o, _ in sorted(cap["gaps"])[:6]:
                print(f"        {o:10s} {gp:6.3f} mm = "
                      f"{gp/trace_min:4.2f} trace(s)")
        else:
            print("     ok -- most of the ring takes a second trace without "
                  "a layer change")

    # ---- RETURN LANE ----------------------------------------------------
    # Both ends on the hub: one end hugs, the other end's net must get back
    # round the outside. Probe a trace-sized window past each end.
    lanes = []
    if hub in cop:
        hubnets = {p.get("net") for p in comps[hub]["pads"] if p.get("net")}
        others = unary_union([g for d, g in cop.items() if d != hub])
        for o, go in cop.items():
            c = comps[o]
            if o == hub or len(c["pads"]) != 2:
                continue
            gp = cop[hub].distance(go)
            # Only a RING part has this problem. A part 36 mm away reaches
            # the hub through open board and both its ends probe 100% free,
            # which is true and says nothing -- listing it buries the one
            # row that matters.
            if gp > comfort * 2:
                continue
            on_hub = [p.get("net") for p in c["pads"]
                      if p.get("net") in hubnets and p.get("net") != "GND"]
            if len(on_hub) < 2:
                continue
            b = go.bounds
            wd, ht = b[2] - b[0], b[3] - b[1]
            ax = (1, 0) if wd >= ht else (0, 1)
            cx, cy = c["at_mm"]
            free = []
            rest = unary_union([g for d, g in cop.items() if d not in (hub, o)])
            for s in (-1, 1):
                px = cx + s * ax[0] * (max(wd, ht) / 2 + trace_min)
                py = cy + s * ax[1] * (max(wd, ht) / 2 + trace_min)
                h = trace_min
                probe = box(px - h, py - h, px + h, py + h)
                lbl = ("+x" if s > 0 else "-x") if ax[0] else \
                      ("+y" if s > 0 else "-y")
                free.append((probe.difference(rest).area / probe.area, lbl))
            free.sort(reverse=True)
            lanes.append((free[0], free[1], o, on_hub, gp))
    if lanes:
        print(f"\n  RETURN LANE -- {len(lanes)} ring part(s) with BOTH ends "
              f"on {hub}'s nets")
        for hi, lo, o, nets, gp in sorted(lanes, key=lambda r: r[0][0]):
            verdict = (f"lane is {hi[1]} -- keep it clear" if hi[0] >= 0.55
                       else "TIGHT -- neither end has a clear lane")
            print(f"     {o:10s} {'/'.join(str(x) for x in nets):22s} "
                  f"hub gap {gp:5.3f} mm   {hi[1]} {hi[0]*100:5.1f}% / "
                  f"{lo[1]} {lo[0]*100:5.1f}%   {verdict}")
        print("     (the hub gap is a HUG for one net; the other net's "
              "return must go round an END, not through it)")

    if a.json:
        print(json.dumps({"trace_min_mm": round(trace_min, 4),
                          "trace_2_mm": round(trace_2, 4),
                          "comfort_mm": round(comfort, 4),
                          "sealed": sealed_total, "tight": tight_total,
                          "ring_one_trace": cap["one"],
                          "ring_two_trace": cap["two"]}))
    print("\n  SCOPE: pairwise copper gaps only. This does NOT prove a pin "
          "can escape --\n         three individually-clear neighbours can "
          "still wall one in. Pair it\n         with routability.py "
          "(aggregate demand) and route the board before\n         believing "
          "any of us.")
    print(f"\nVERDICT: {'FAIL -- a foreign net cannot pass between a listed pair' if sealed_total else 'ok -- no pair seals out a net that needs through'}")
    return 1 if sealed_total else 0


if __name__ == "__main__":
    raise SystemExit(main())
