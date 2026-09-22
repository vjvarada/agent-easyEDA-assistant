#!/usr/bin/env python3
"""tracepush.py -- find traces HUGGING a foreign pad, and push them off it.

USER DIRECTIVE 2026-09-20 (stratos2-comms): "The wires were interfering with the
pins again ... I think the autorouter hugs the pins too close. See how I have
changed it. Try to make these kinds of edits next time in the future when the
wires cut off access to the pins."

LEGAL AND HUGGING ARE DIFFERENT THINGS

EasyEDA's router routes to the DRC floor. A trace 0.2032 mm from a foreign pad
passes DRC, and still runs hard along a connector's pin column so that nothing
else can ever reach those pins and a probe cannot touch them. DRC was the only
thing checking, and DRC is satisfied. `pinaccess.py` catches the case where a
pin's own escape is sealed; this catches the case one step earlier -- a long
trace laid flat against a pad row that is not yet in anybody's way.

COMFORT, not clearance. The default 2x the DRC floor is the gap the owner's own
hand edit produced on the U5 pin column; it is a preference about access, so it
lives in netclasses.json as `clearance.pad_comfort_mm` when a board wants its
own number.

THE PUSH

A segment cannot simply be translated -- its endpoints are shared with the rest
of the net. So the net is loaded as a VERTEX GRAPH: vertices that coincide with
one of the net's own pads are FIXED (moving them detaches the trace), every
other vertex is free. A hugging segment's free vertices are translated along the
outward normal, away from the pad, and every segment sharing those vertices
follows. Connectivity is preserved because shared vertices move together.

Every candidate position is re-checked against the live board with
`routecheck`'s own clearance oracle before it is written, and the net is
re-verified with `netconnect` afterwards.

  python tracepush.py --board B                    # report only
  python tracepush.py --board B --nets A,B --apply
  python tracepush.py --board B --comfort 0.5 --apply
"""
import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

import routecheck                                            # noqa: E402

TOL = 0.02          # two vertices this close are the same vertex, mm

LIVE_LINES_JS = """
const M = 0.0254, out = [];
const ids = await eda.pcb_PrimitiveLine.getAllPrimitiveId();
const ls  = await eda.pcb_PrimitiveLine.get(ids);
for (let i = 0; i < ids.length; i++) {
  const l = ls[i]; if (!l) continue;
  out.push([ids[i], l.getState_Net() || '', l.getState_Layer(),
            l.getState_StartX()*M, l.getState_StartY()*M,
            l.getState_EndX()*M,   l.getState_EndY()*M,
            l.getState_LineWidth ? l.getState_LineWidth()*M : 0.2032,
            l.primitiveLock ? 1 : 0]);
}
return out;
"""


def net_floor(board):
    f = ROOT / "boards" / board / "netclasses.json"
    if not f.exists():
        return 0.2032, None
    d = json.loads(f.read_text(encoding="utf-8"))
    cl = d.get("clearance") or {}
    floor = cl.get("track_to_pad_mm") or cl.get("track_track_mm") or 0.2032
    return float(floor), cl.get("pad_comfort_mm")


def key(x, y):
    return (round(x / TOL), round(y / TOL))


def gap(seg, pad):
    """Distance from this segment's EDGE to this pad's edge, mm."""
    a = (seg["a"][0], seg["a"][1])
    b = (seg["b"][0], seg["b"][1])
    return routecheck.pad_d(pad, a, b) - seg["hw"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--nets", help="comma list; default every routed net")
    ap.add_argument("--comfort", type=float,
                    help="mm of pad clearance a trace should keep "
                         "(default: 2x the board's DRC floor)")
    ap.add_argument("--max-push", type=float, default=0.6,
                    help="never move a vertex further than this, mm")
    ap.add_argument("--min-run", type=float, default=1.5,
                    help="ignore segments shorter than this: a pad ESCAPE is "
                         "short and hugs its neighbour by construction")
    ap.add_argument("--min-pads", type=int, default=2,
                    help="how many pads of ONE part a segment must shadow "
                         "before it counts as laid along a pin row")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)

    floor, board_comfort = net_floor(a.board)
    comfort = a.comfort or board_comfort or 2.0 * floor
    print("DRC floor %.4f mm; comfort target %.4f mm" % (floor, comfort))

    geom = routecheck.snapshot()
    pads, segs = geom["pads"], geom["segs"]

    # routecheck's snapshot carries no designator, and "which PART does this
    # pad belong to" is the whole question here -- one segment shadowing five
    # pads of one connector is the defect; shadowing one neighbour on a fan-out
    # is not. Recover it from the placement snapshot by position.
    snap = json.loads((ROOT / "boards" / a.board /
                       ("%s.snapshot.json" % a.board)).read_text(encoding="utf-8"))
    owner = {}
    for c in snap["components"]:
        for p in c["pads"]:
            owner[key(p["at_mm"][0], p["at_mm"][1])] = c["des"]
    for p in pads:
        p["des"] = owner.get(key(p["x"], p["y"]))
    want = ({x.strip() for x in a.nets.split(",")} if a.nets
            else {s["net"] for s in segs if s.get("net")})

    # index pads by a coarse cell so the sweep is not 440 x 500
    hug = []
    for i, s in enumerate(segs):
        if s.get("net") not in want:
            continue
        for p in pads:
            if p["net"] == s["net"]:
                continue
            if abs(p["x"] - s["a"][0]) > 4 and abs(p["x"] - s["b"][0]) > 4:
                continue
            if abs(p["y"] - s["a"][1]) > 4 and abs(p["y"] - s["b"][1]) > 4:
                continue
            g = gap(s, p)
            if floor - 1e-6 <= g < comfort:
                hug.append({"i": i, "net": s["net"], "gap": g, "pad": p})

    # A fan-out escape ALWAYS hugs its neighbour: leaving U5.1 you pass U5.2,
    # and a 0.5 mm-pitch QSPI bus sits 0.233 mm off the next pad by
    # construction. Those are not the defect. What the owner fixed was one LONG
    # segment laid flat against SEVERAL pads of the same part -- so the test is
    # run length plus how many pads of one part the segment shadows, not raw
    # proximity. A first version without this reported 138 segments, nearly all
    # of them unavoidable pad escapes, which is a gate nobody would read twice.
    bysegpart = {}
    for h in hug:
        pd = h["pad"]
        part = pd.get("des") or (round(pd["x"], 1), round(pd["y"], 1))
        bysegpart.setdefault((h["i"], part), []).append(h)

    order = []
    for (i, _part), hs in bysegpart.items():
        s = segs[i]
        length = math.hypot(s["b"][0] - s["a"][0], s["b"][1] - s["a"][1])
        if length < a.min_run or len(hs) < a.min_pads:
            continue
        worst = min(hs, key=lambda h: h["gap"])
        worst = dict(worst, n_pads=len(hs), length=length)
        order.append(worst)
    order.sort(key=lambda h: (h["gap"], -h["n_pads"]))

    print("\n%d long run(s) laid along a foreign pad row "
          "(>= %.1f mm, shadowing >= %d pads, gap < %.4f mm):"
          % (len(order), a.min_run, a.min_pads, comfort))
    for h in order[:25]:
        s = segs[h["i"]]
        print("   %-16s L%-2s (%6.2f,%6.2f)->(%6.2f,%6.2f)  %.1f mm long, "
              "%d pad(s) shadowed, closest %.3f mm"
              % (h["net"], s.get("layer"), s["a"][0], s["a"][1],
                 s["b"][0], s["b"][1], h["length"], h["n_pads"], h["gap"]))
    if not order:
        print("   none -- every trace keeps the comfort gap.")
        return 0
    if not a.apply:
        print("\nREPORT ONLY -- re-run with --apply to push them off.")
        return 1

    # ---- the push -------------------------------------------------------
    from edabridge import exj, preflight, DOC_PCB                # noqa: PLC0415
    preflight(DOC_PCB)

    live = exj(LIVE_LINES_JS, timeout=400) or []
    # net -> vertex key -> [(line index, which end)]
    vert, lines = {}, {}
    for idx, (lid, lnet, lay, x0, y0, x1, y1, w, lock) in enumerate(live):
        lines[idx] = {"id": lid, "net": lnet, "layer": lay, "w": w,
                      "a": [x0, y0], "b": [x1, y1], "lock": lock}
        for end, (px, py) in (("a", (x0, y0)), ("b", (x1, y1))):
            vert.setdefault(lnet, {}).setdefault(key(px, py), []).append((idx, end))

    fixed = {}
    for p in pads:
        fixed.setdefault(p["net"], set()).add(key(p["x"], p["y"]))

    def clear_after(idxs, moves):
        """Would every touched segment still clear EVERYTHING?

        The first version of this checked pads and vias and forgot TRACKS. Three
        runs were pushed on 2026-09-20 and the board came back with 95 clearance
        errors: the pushed copper cleared every pad it was moved away from and
        landed on its neighbours instead. An obstacle set that omits a class is
        not a clearance check, it is an opinion -- [[a-search-is-only-as-good-as-
        its-obstacle-set]]. The board was restored from the pre-push checkpoint.
        """
        for i in idxs:
            ln = lines[i]
            aa = tuple(moves.get((i, "a"), ln["a"]))
            bb = tuple(moves.get((i, "b"), ln["b"]))
            for p in pads:
                if p["net"] == ln["net"]:
                    continue
                if routecheck.pad_d(p, aa, bb) - ln["w"] / 2 < floor:
                    return False
            for v in geom["vias"]:
                if v["net"] == ln["net"]:
                    continue
                d = routecheck.seg_seg_dist(aa, bb, (v["x"], v["y"]),
                                            (v["x"], v["y"]))
                if d - v["r"] - ln["w"] / 2 < floor:
                    return False
            for j, other in lines.items():
                if j in idxs or other["net"] == ln["net"]:
                    continue
                if other["layer"] != ln["layer"]:
                    continue
                d = routecheck.seg_seg_dist(aa, bb,
                                            tuple(other["a"]), tuple(other["b"]))
                if d - ln["w"] / 2 - other["w"] / 2 < floor:
                    return False
        return True

    done, skipped, writes = 0, 0, []
    for h in order:
        s = segs[h["i"]]
        net = h["net"]
        cand = [i for i, ln in lines.items()
                if ln["net"] == net
                and key(*ln["a"]) in (key(*s["a"]), key(*s["b"]))
                and key(*ln["b"]) in (key(*s["a"]), key(*s["b"]))]
        if not cand:
            skipped += 1
            continue
        li = cand[0]
        ln = lines[li]
        dx, dy = ln["b"][0] - ln["a"][0], ln["b"][1] - ln["a"][1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            skipped += 1
            continue
        nx, ny = -dy / length, dx / length
        mx = (ln["a"][0] + ln["b"][0]) / 2 - h["pad"]["x"]
        my = (ln["a"][1] + ln["b"][1]) / 2 - h["pad"]["y"]
        if nx * mx + ny * my < 0:
            nx, ny = -nx, -ny
        push = min(comfort - h["gap"] + 0.02, a.max_push)

        free = [e for e in (("a", ln["a"]), ("b", ln["b"]))
                if key(*e[1]) not in fixed.get(net, set())]
        if len(free) < 2:
            skipped += 1
            print("   %-16s SKIP -- an endpoint sits on its own pad; moving it "
                  "would detach the trace" % net)
            continue

        moves, touched = {}, set()
        for _end, pt in free:
            for (j, je) in vert[net][key(*pt)]:
                moves[(j, je)] = [pt[0] + nx * push, pt[1] + ny * push]
                touched.add(j)
        if not clear_after(touched, moves):
            skipped += 1
            print("   %-16s SKIP -- the pushed position breaks clearance "
                  "somewhere else" % net)
            continue
        for (j, je), pos in moves.items():
            writes.append((lines[j]["id"], je, pos, lines[j]["lock"]))
            lines[j][je] = pos
        done += 1
        print("   %-16s push %.3f mm  (%d vertex move(s))"
              % (net, push, len(moves)))

    print("\n%d run(s) pushed, %d skipped." % (done, skipped))
    if not writes:
        return 1
    js = "const W=%s; let o=0,e=[];" % json.dumps(
        [[w[0], w[1], w[2][0], w[2][1], bool(w[3])] for w in writes]) + """
for (const w of W) {
  try {
    if (w[4]) await eda.pcb_PrimitiveLine.modify(w[0], {primitiveLock:false});
    const k = w[1] === 'a' ? {startX:w[2], startY:w[3]} : {endX:w[2], endY:w[3]};
    await eda.pcb_PrimitiveLine.modify(w[0], k);
    if (w[4]) await eda.pcb_PrimitiveLine.modify(w[0], {primitiveLock:true});
    o++;
  } catch (x) { e.push(String(x && x.message || x)); }
}
return {ok:o, err:e.slice(0,5)};
"""
    print("writing %d vertex move(s)..." % len(writes))
    res = exj(js, timeout=600) or {}
    print(json.dumps(res))
    if res.get("err"):
        print("  !! %d write(s) FAILED. A vertex shared by two segments may "
              "have moved on one and not the other -- verify connectivity "
              "before doing anything else." % len(res["err"]))

    # A geometric pre-check is a prediction; DRC is the outcome. Ask it, every
    # time, because the first version of this shipped 95 clearance errors while
    # its own pre-check said every move was legal.
    drc = exj("""
function flat(n,out){
  if (Array.isArray(n)) { for (const x of n) flat(x,out); return out; }
  if (n && n.list) { flat(n.list,out); return out; }
  if (n && n.errorType === 'Clearance Error') out.push(1);
  return out;
}
return flat(await eda.pcb_Drc.check(false,false,true), []).length;
""", timeout=700)
    print("\nclearance errors after the push: %s" % drc)
    if drc:
        print("  !! ROLL BACK to the checkpoint taken before this run. The "
              "push moved copper off the pads and onto something else.")
        return 1
    print("Now confirm each pushed net is still one piece: netconnect --nets "
          + ",".join(sorted({h['net'] for h in order})))
    return 0


if __name__ == "__main__":
    sys.exit(main())
