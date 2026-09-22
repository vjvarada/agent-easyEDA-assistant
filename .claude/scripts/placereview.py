#!/usr/bin/env python3
"""placereview.py -- does the placement follow the design, block by block and edge by edge?

    python placereview.py --board stratos2-comms-kicad

The gates say whether a placement is LEGAL (placescore) and whether it ROUTES (routability). This
says whether it is the placement a designer meant, which is a different question and was going
unasked. Four things, each measured, each with the number that says how bad:

  1. SATELLITE DISTANCE  -- every part with `serves` and how far it is from the pad it serves.
                            The datasheet question: are the decouplers at the pins?
  2. BLOCK COHESION      -- for every block, how far its members are from the anchor and how much
                            of the block's bounding box is air. A block whose members are spread
                            over the board is not a block, whatever the plan says.
  3. EDGE HINTS          -- every block whose plan says `edge`, and its distance from that edge.
                            An antenna u.FL in the middle of the board is wrong even when legal.
  4. BLOCK ADJACENCY     -- for every pair of blocks that share signal nets, the distance between
                            them against how many nets they share. Connected blocks far apart is
                            the rat's nest crossing the whole board.

Verdict lines name the offenders with numbers, so the fix is a decision rather than a search.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAR_MM = 3.0          # a served satellite further than this from its pad is not "at" it
FAR_FINE_MM = 4.6     # ... unless the pad is on a fine-pitch part, where pcbcompose keeps a 2.8 mm
                      # fan-out corridor (FINE_CORRIDOR) on purpose: the RP2350's ring sits at
                      # 4.1-4.5 mm and is right; 3.0 called all thirteen of it wrong.
FINE_PITCH_MM = 0.65
COHESION_MM = 12.0    # a member further than this from its anchor has left the block
EDGE_MM = 4.0         # an edge-hinted block's anchor further than this from that edge is not on it


NL = chr(10)


def load(board: str):
    bd = kicadlib.board_dir(board)
    snap = json.loads((bd / f"{board}.snapshot.json").read_text(encoding="utf-8"))
    plan = json.loads((bd / "pcbplan.json").read_text(encoding="utf-8"))
    nc_p = bd / "netclasses.json"
    nc = json.loads(nc_p.read_text(encoding="utf-8")) if nc_p.exists() else {}
    return snap, plan, nc


def is_fine_pitch(comp) -> bool:
    """Same test pcbcompose uses to grant a part its fan-out corridor: >= 8 small SMD pads
    whose nearest-neighbour pitch is under FINE_PITCH_MM."""
    pads = [p for p in comp.get("pads", []) if not p.get("hole")]
    small = [p for p in pads if float(p.get("w_mm", 1)) * float(p.get("h_mm", 1)) < 1.0]
    if len(small) < 8:
        return False
    pts = [tuple(p["at_mm"]) for p in small]
    best = 1e9
    for i, a in enumerate(pts):
        for b in pts[i + 1:]:
            d = math.hypot(a[0] - b[0], a[1] - b[1])
            if d > 1e-6:
                best = min(best, d)
    return best < FINE_PITCH_MM


def outline_box(snap):
    segs = snap.get("outline_segments_mm") or []
    xs = [p for s in segs for p in (s[0], s[2])]
    ys = [p for s in segs for p in (s[1], s[3])]
    return [min(xs), min(ys), max(xs), max(ys)]


def spine_parts(board: str) -> dict[str, str]:
    """Parts the block templates mark as members of a BUS SPINE, and the role they hold.

    A spine member is not a satellite that drifted: the ESD belongs at the bus CONNECTOR and the
    termination belongs between the connector and the transceiver, so both are far from the
    anchor BY DESIGN. Measured off the fabricated avionics board, the ESD sits 13.1 mm from the
    transceiver -- judged as a satellite that reads as the worst stray on the board, and the
    human placement would fail the same way.
    """
    f = kicadlib.board_dir(board) / "block-templates.json"
    if not f.exists():
        return {}
    try:
        t = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, str] = {}
    for blk in (t.get("matched") or {}).values():
        for ref, slot in (blk.get("placed") or {}).items():
            role = str(slot.get("role") or "")
            if role.startswith("spine:"):
                out[ref] = role
    return out


def review(board: str) -> dict:
    snap, plan, nc = load(board)
    spine = spine_parts(board)
    comps = {c["des"]: c for c in snap["components"]}
    planes = set((nc.get("plane") or {}).get("nets") or []) | {"GND"}
    ob = outline_box(snap)
    out = {"board": board, "satellites": [], "blocks": [], "edges": [], "adjacency": []}

    # 1. satellites ------------------------------------------------------------------------------
    for b in plan["blocks"]:
        for q in b["parts"]:
            spec = q.get("serves")
            if not spec or q["id"] not in comps:
                continue
            tgt, _, pin = spec.partition(".")
            t = comps.get(tgt)
            if not t:
                continue
            tp = next((p for p in t["pads"] if str(p["n"]) == pin), None)
            if not tp:
                continue
            c = comps[q["id"]]
            d = min(math.hypot(p["at_mm"][0] - tp["at_mm"][0], p["at_mm"][1] - tp["at_mm"][1])
                    for p in c["pads"])
            fine = is_fine_pitch(t)
            role = spine.get(q["id"])
            out["satellites"].append({"part": q["id"], "serves": spec, "block": b["name"],
                                      "mm": round(d, 2),
                                      "far": (not role) and d > (FAR_FINE_MM if fine else FAR_MM),
                                      "fine": fine, "spine": role})

    # 2. cohesion --------------------------------------------------------------------------------
    for b in plan["blocks"]:
        members = [m for m in [b["anchor"]] + [q["id"] for q in b["parts"]] if m in comps]
        if len(members) < 2:
            continue
        a = comps[b["anchor"]] if b["anchor"] in comps else comps[members[0]]
        dist = {m: math.hypot(comps[m]["at_mm"][0] - a["at_mm"][0],
                              comps[m]["at_mm"][1] - a["at_mm"][1]) for m in members}
        xs = [p["at_mm"][0] for m in members for p in comps[m]["pads"]]
        ys = [p["at_mm"][1] for m in members for p in comps[m]["pads"]]
        bw, bh = max(xs) - min(xs), max(ys) - min(ys)
        strays = sorted((round(d, 1), m) for m, d in dist.items()
                        if d > COHESION_MM and m not in spine)
        out["blocks"].append({"block": b["name"], "anchor": b["anchor"], "n": len(members),
                              "bbox_mm": [round(bw, 1), round(bh, 1)],
                              "worst_mm": round(max(dist.values()), 1),
                              "strays": strays,
                              "spine": sorted(m for m in members if m in spine)})

    # 3. edges -----------------------------------------------------------------------------------
    for b in plan["blocks"]:
        e = b.get("edge")
        if not e or b["anchor"] not in comps:
            continue
        c = comps[b["anchor"]]
        if c.get("lock"):
            continue        # the user put it where it is; a stale plan note is not a finding
        xs = [p["at_mm"][0] for p in c["pads"]]
        ys = [p["at_mm"][1] for p in c["pads"]]
        gap = {"W": min(xs) - ob[0], "E": ob[2] - max(xs),
               "N": min(ys) - ob[1], "S": ob[3] - max(ys)}
        nearest = min(gap, key=gap.get)
        out["edges"].append({"block": b["name"], "anchor": b["anchor"], "wants": e,
                             "gap_mm": round(gap[e], 1), "nearest_edge": nearest,
                             "nearest_gap_mm": round(gap[nearest], 1),
                             # a block may state its own reach (`edge_gap_mm` in pcbplan.json) when
                             # what faces the edge is a lane or a connector, not the anchor's courtyard
                             "ok": gap[e] <= float(b.get("edge_gap_mm") or EDGE_MM)})

    # 4. adjacency -------------------------------------------------------------------------------
    block_of = {}
    for b in plan["blocks"]:
        for m in [b["anchor"]] + [q["id"] for q in b["parts"]]:
            block_of[m] = b["name"]
    nets_of_block = defaultdict(set)
    for m, c in comps.items():
        bn = block_of.get(m)
        if not bn:
            continue
        for p in c["pads"]:
            n = p["net"]
            if n and n not in planes and not n.startswith("unconnected-"):
                nets_of_block[bn].add(n)
    centroid = {}
    for b in plan["blocks"]:
        ms = [m for m in [b["anchor"]] + [q["id"] for q in b["parts"]] if m in comps]
        if ms:
            centroid[b["name"]] = (sum(comps[m]["at_mm"][0] for m in ms) / len(ms),
                                   sum(comps[m]["at_mm"][1] for m in ms) / len(ms))
    names = [b["name"] for b in plan["blocks"] if b["name"] in centroid]
    for i, x in enumerate(names):
        for y in names[i + 1:]:
            shared = nets_of_block[x] & nets_of_block[y]
            if not shared:
                continue
            d = math.hypot(centroid[x][0] - centroid[y][0], centroid[x][1] - centroid[y][1])
            out["adjacency"].append({"a": x, "b": y, "shared": len(shared), "mm": round(d, 1),
                                     "nets": sorted(shared)[:4]})
    out["adjacency"].sort(key=lambda r: -r["shared"] * r["mm"])
    return out


def connector_reach(snap, plan) -> list:
    """5. Every net that reaches a LOCKED connector, and how far its far end sits from it.

    A net's real destination is the fixed part at its end, and the walk there goes THROUGH parts
    that are not placed yet. Scoring a placement only against partners already on the board makes
    the most orientation-critical nets weigh nothing: on 2026-09-15 the RP2350's USB pair reached
    J4 through R28/R29, two series resistors still staged in the gallery, so USB_DM and USB_DP
    contributed exactly zero and the MCU was seated with its USB pins pointing away from the USB
    connector. The user saw it at a glance -- "the USB can come from the top" -- because a human
    follows the net to the connector.

    This prints the FACT, not a verdict: which nets tie to each locked connector and how far away
    their other end is. An aggregate "should this block be turned?" score was tried and cut -- it
    read the MCU as wrongly-facing purely because most of its pins are nearer the stack connector
    at the other end of the board, which is not a thing anyone should act on.
    """
    comps = {c["des"]: c for c in snap["components"]}
    locked = {d for d, c in comps.items() if c.get("lock")}
    if not locked:
        return []
    netpads = {}
    for d, c in comps.items():
        for q in c["pads"]:
            n = q.get("net")
            if n and not n.startswith("unconnected-") and n != "GND":
                netpads.setdefault(n, []).append((d, q["at_mm"]))
    adj = {}
    for n, v in netpads.items():
        for d, _ in v:
            adj.setdefault(d, set()).update(x for x, _ in v if x != d)

    out = []
    for L in sorted(locked):
        lat = comps[L]["at_mm"]
        lnets = {q.get("net") for q in comps[L]["pads"]} - {None, "GND"}
        # one net-hop out of the connector, then the far end of whatever it lands on
        rows = []
        for n in sorted(x for x in lnets if x and not x.startswith("unconnected-")):
            for d, at in netpads.get(n, []):
                if d == L or d in locked:
                    continue
                for n2 in {q.get("net") for q in comps[d]["pads"]} - {None, "GND", n}:
                    for d2, at2 in netpads.get(n2, []):
                        if d2 in (d, L) or d2 in locked:
                            continue
                        rows.append((round(math.dist(at2, lat), 1), n2, d2))
                rows.append((round(math.dist(at, lat), 1), n, d))
        seen, keep = set(), []
        for mm, n, d in sorted(rows, reverse=True):
            if (n, d) in seen:
                continue
            seen.add((n, d)); keep.append({"mm": mm, "net": n, "part": d})
        if keep:
            out.append({"connector": L, "at": [round(v, 1) for v in lat], "nets": keep[:6]})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--json")
    a = ap.parse_args()
    r = review(a.board)

    sat = r["satellites"]
    far = [s for s in sat if s["far"]]
    print(f"PLACEMENT REVIEW -- {a.board}\n")
    print(f"1. SATELLITES: {len(far)}/{len(sat)} further than {FAR_MM} mm from the pad they serve "
          f"({FAR_FINE_MM} mm on a fine-pitch part, where a fan-out corridor is kept on purpose)")
    by_blk = {}
    for s_ in sat:
        by_blk.setdefault(s_["block"], []).append(s_["mm"])
    rings = sorted(((sorted(v)[len(v) // 2], max(v) - min(v), k, len(v)) for k, v in by_blk.items() if len(v) >= 3),
                   key=lambda r: -r[0])
    for med, spread, k, n_ in rings[:6]:
        print(f"     ring {k:<14} {n_:2d} satellites, median {med:.1f} mm, spread {spread:.1f} mm")
    for s in sorted(far, key=lambda s: -s["mm"])[:12]:
        print(f"     {s['part']:<6} -> {s['serves']:<10} {s['mm']:6.1f} mm   {s['block']}")
    onspine = [s for s in sat if s.get("spine")]
    if onspine:
        print(f"   {len(onspine)} on a BUS SPINE, not counted above -- these belong at the "
              f"connector end, not at the anchor:")
        for s in sorted(onspine, key=lambda s: -s["mm"]):
            print(f"     {s['part']:<6} -> {s['serves']:<10} {s['mm']:6.1f} mm   "
                  f"{s['block']}  [{s['spine']}]")

    print(f"\n2. BLOCK COHESION: members further than {COHESION_MM} mm from their anchor")
    bad = [b for b in r["blocks"] if b["strays"]]
    for b in sorted(bad, key=lambda b: -len(b["strays"])):
        if b.get("spine"):
            print(f"     {b['block']:<14} anchor {b['anchor']:<5} spine members excluded: "
                  f"{', '.join(b['spine'])}")
        print(f"     {b['block']:<14} anchor {b['anchor']:<5} {len(b['strays'])}/{b['n']-1} strayed, "
              f"worst {b['worst_mm']} mm, bbox {b['bbox_mm'][0]} x {b['bbox_mm'][1]}: "
              + ", ".join(f"{m} {d}" for d, m in b["strays"][:6]))
    if not bad:
        print("     every block holds together")

    print(f"\n3. EDGE HINTS: blocks the plan puts on an edge")
    for e in r["edges"]:
        mark = "ok " if e["ok"] else "NOT"
        print(f"     {mark} {e['block']:<12} {e['anchor']:<5} wants {e['wants']}  "
              f"{e['gap_mm']:5.1f} mm from it  (nearest edge {e['nearest_edge']} at {e['nearest_gap_mm']} mm)")

    print(f"\n4. BLOCK ADJACENCY: connected blocks that are far apart  (shared signal nets x mm)")
    for p in r["adjacency"][:10]:
        print(f"     {p['a']:<14} <-> {p['b']:<14} {p['shared']:2d} net(s) {p['mm']:5.1f} mm apart   "
              + ", ".join(p["nets"]))

    snap2, plan2, _nc2 = load(a.board)
    reach = connector_reach(snap2, plan2)
    if reach:
        print(f"{NL}5. CONNECTOR REACH: what each LOCKED connector's nets still have to cross")
        for c in reach:
            print(f"     {c['connector']:<5} at {c['at']}")
            for n in c["nets"]:
                print(f"        {n['net']:<14} {n['part']:<6} {n['mm']:6.1f} mm away")
    r["connector_reach"] = reach
    if a.json:
        Path(a.json).write_text(json.dumps(r, indent=1), encoding="utf-8")
        print(f"\n-> {a.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
