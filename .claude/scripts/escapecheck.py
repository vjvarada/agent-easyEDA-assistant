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

    trace_min   = w + 2*track_pad     one trace can pass
    comfort     = 1.5 x trace_min     the practitioner's rule of thumb -- room
                                      to escape without the router necking down
                                      or detouring to another layer

Measured on PAD COPPER, not courtyards. What blocks a trace is copper; the
courtyard's IPC excess is an assembly margin and the router may use it.

Usage:
    python .claude/scripts/escapecheck.py --board <b> [--from snap]
                                          [--comfort 1.5] [--min-pads 4]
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
    comfort = a.comfort * trace_min

    comps = {c["des"]: c for c in snap["components"]}
    cop = {d: pad_copper(c) for d, c in comps.items()}
    cop = {d: g for d, g in cop.items() if g is not None}

    ics = [d for d, c in comps.items() if len(c["pads"]) >= a.min_pads]
    print(f"escapecheck -- board {a.board}")
    print(f"  min trace {w*1000:.0f} um, track-pad clearance "
          f"{m['track_pad']*1000:.0f} um")
    print(f"  ONE trace needs {trace_min:.3f} mm of copper-to-copper gap; "
          f"comfortable = {a.comfort:g}x = {comfort:.3f} mm")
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
                (hug if shares else sealed).append((gp, o))
            elif gp < comfort:
                tight.append((gp, o))
        sealed_total += len(sealed)
        tight_total += len(tight)
        rows.append((d, near, sealed, tight, hug))

    rows.sort(key=lambda r: (-len(r[2]), -len(r[3]),
                             r[1][0][0] if r[1] else 99))
    for d, near, sealed, tight, hug in rows:
        if not near:
            continue
        worst = near[0]
        tag = ("SEALED" if sealed else "tight" if tight else "ok")
        print(f"  {tag:6s} {d:9s} nearest {worst[1]:9s} {worst[0]:6.3f} mm "
              f"= {worst[0]/trace_min:4.2f} trace(s)   "
              f"[{len(sealed)} sealed, {len(tight)} tight, "
              f"{len(near)} neighbour(s) in ring]")
        for gp, o in sealed:
            print(f"           SEALED  <-> {o:9s} {gp:6.3f} mm "
                  f"-- no trace can pass between them")
        for gp, o in tight[:3]:
            print(f"           tight   <-> {o:9s} {gp:6.3f} mm "
                  f"= {gp/trace_min:4.2f} trace(s)")
        for gp, o in hug[:3]:
            print(f"           hug     <-> {o:9s} {gp:6.3f} mm "
                  f"-- shares a net; closing this gap is the point")

    print(f"\n  {sealed_total} sealed gap(s), {tight_total} tight gap(s) "
          f"across {len(ics)} part(s)")
    if a.json:
        print(json.dumps({"trace_min_mm": round(trace_min, 4),
                          "comfort_mm": round(comfort, 4),
                          "sealed": sealed_total, "tight": tight_total}))
    print(f"\nVERDICT: {'FAIL -- a pin sector admits no trace' if sealed_total else 'ok -- every IC ring admits at least one trace'}")
    return 1 if sealed_total else 0


if __name__ == "__main__":
    raise SystemExit(main())
