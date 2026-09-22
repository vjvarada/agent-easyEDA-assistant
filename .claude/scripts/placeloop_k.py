#!/usr/bin/env python3
"""placeloop_k.py -- one bounded iteration of the AI-in-the-loop placement.

    python placeloop_k.py --board stratos2-comms-kicad            # run iteration N+1, score it
    python placeloop_k.py --board stratos2-comms-kicad --reset    # start the loop over
    python placeloop_k.py --board stratos2-comms-kicad --status   # where the loop stands

THE LOOP. The model writes boards/<b>/floorplan.json (which block goes where, at what rotation);
this runs the engine on a lab copy with those anchors pinned, and scores the result with the
pipeline's own gates -- placescore (legality), placereview (does it follow the design), a render
-- into one scorecard. The model reads the scorecard, changes the floorplan, runs the next
iteration. Purely programmatic placement stalled for a day on which-block-goes-where; that is a
handful of design decisions and they are the model's to make. The satellites are geometry, and
the engine does geometry.

THE BOUNDS, enforced here and not by anyone's discipline:
  * MAX_ITER iterations per loop, MAX_MINUTES of wall clock from the first iteration; past
    either, this refuses to run and says so. `--reset` starts a new loop deliberately.
  * A STALL is three iterations without the hard-violation count or the review score falling.
    Reported, and the loop is told to stop changing things and hand the board to the user.
  * The lab copy is what gets scored; the board itself is written only by `--apply`, which is a
    separate, deliberate command and refuses unless the last scorecard has 0 hard violations
    (the same rule the rest of the pipeline uses).

Scorecard: .tmp/placeloop/<b>/iter-<n>.json + iter-<n>.png, and a one-screen summary printed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
# pcbcompose is imported IN-PROCESS by overlaps_by_block and reads AGENT_CACHE_DIR at import time;
# setting it only in the subprocess env left pc.CACHE on the EasyEDA cache, every part without a
# box, and the scorecard's by-block section silently empty for three iterations.
os.environ.setdefault("AGENT_CACHE_DIR", str(HERE / "cache-kicad"))
import kicadlib  # noqa: E402
import livehub   # noqa: E402  -- every step goes to the live panel's activity strip (:3838)

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MAX_ITER = 8
MAX_MINUTES = 45
STALL_ITERS = 3
ENV = {**os.environ, "AGENT_CACHE_DIR": str(HERE / "cache-kicad"), "PYTHONIOENCODING": "utf-8"}


def sh(args, timeout=1800):
    r = subprocess.run([sys.executable, *args], capture_output=True, text=True, cwd=str(ROOT),
                       env=ENV, timeout=timeout)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def lab_of(board: str) -> str:
    return f"_lab-{board}"


def state_path(board: str) -> Path:
    d = ROOT / ".tmp" / "placeloop" / board
    d.mkdir(parents=True, exist_ok=True)
    return d / "loop.json"


def load_state(board: str) -> dict:
    p = state_path(board)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"iters": [], "started": None}


def save_state(board: str, st: dict) -> None:
    state_path(board).write_text(json.dumps(st, indent=1), encoding="utf-8")


def overlaps_by_block(board_dir: Path, lab: str) -> dict:
    """Every courtyard-overlap pair on the lab board, aggregated by BLOCK pair, plus the parts
    outside the outline and on a mounting-hole keep-out, each with its block. placescore lists
    only its ten worst pairs; the floorplan needs to know which blocks were put on top of each
    other, and that is a different question from which pair is the largest."""
    import pcbcompose as pc
    snap = json.loads((ROOT / "boards" / lab / f"{lab}.snapshot.json").read_text(encoding="utf-8"))
    plan = json.loads((board_dir / "pcbplan.json").read_text(encoding="utf-8"))
    cache = json.loads(pc.CACHE.read_text(encoding="utf-8"))["footprints"]
    blk = {}
    for b in plan["blocks"]:
        for m in [b["anchor"]] + [q["id"] for q in b["parts"]]:
            blk[m] = b["name"]
    boxes = {}
    for c in snap["components"]:
        e = cache.get(c["footprint"])
        if e:
            boxes[c["des"]] = pc.part_box(e, c["at_mm"], c["rot"], c["layer"])
    names = sorted(boxes)
    pairs = {}
    for i, a in enumerate(names):
        ba = boxes[a]
        for b in names[i + 1:]:
            bb = boxes[b]
            if ba[0] < bb[2] and ba[2] > bb[0] and ba[1] < bb[3] and ba[3] > bb[1]:
                k = tuple(sorted((blk.get(a, "?"), blk.get(b, "?"))))
                pairs.setdefault(k, []).append((a, b))
    segs = snap.get("outline_segments_mm") or []
    xs = [q for s_ in segs for q in (s_[0], s_[2])]
    ys = [q for s_ in segs for q in (s_[1], s_[3])]
    ob = [min(xs), min(ys), max(xs), max(ys)]
    outside = [(m, blk.get(m, "?")) for m, bx in boxes.items()
               if bx[0] < ob[0] or bx[1] < ob[1] or bx[2] > ob[2] or bx[3] > ob[3]]
    holes = []
    for hx, hy, hd in snap.get("mounting_holes_mm") or []:
        r = hd / 2 + 1.4
        for m, bx in boxes.items():
            cx = min(max(hx, bx[0]), bx[2]); cy = min(max(hy, bx[1]), bx[3])
            if (cx - hx) ** 2 + (cy - hy) ** 2 < r * r:
                holes.append((m, blk.get(m, "?"), [hx, hy]))
    return {"pairs": {f"{k[0]} x {k[1]}": v for k, v in sorted(pairs.items(), key=lambda kv: -len(kv[1]))},
            "outside": outside, "holes": holes}


def review_score(rev: dict) -> float:
    """One number for 'does it follow the design', lower is better: mm of satellite excess,
    strayed members x their distance, unmet edge hints x their gap. Not a gate -- a direction."""
    sat = sum(max(0.0, s["mm"] - 3.0) for s in rev.get("satellites", []))
    coh = sum(d for b in rev.get("blocks", []) for d, _m in b.get("strays", []))
    edg = sum(e["gap_mm"] for e in rev.get("edges", []) if not e["ok"])
    return round(sat + coh + edg, 1)


def iterate(board: str) -> int:
    st = load_state(board)
    n = len(st["iters"]) + 1
    now = time.time()
    if st["started"] and (now - st["started"]) / 60 > MAX_MINUTES:
        print(f"STOP: the loop has run {int((now - st['started']) / 60)} min, over the {MAX_MINUTES} min "
              f"bound. Hand the board to the user, or --reset to start a new loop deliberately.")
        livehub.note(lab_of(board), f"placement loop STOPPED: {MAX_MINUTES} min budget used; "
                     f"the board is the user's now", stage="placeloop", refresh=False)
        return 3
    if n > MAX_ITER:
        print(f"STOP: {MAX_ITER} iterations used. Hand the board to the user, or --reset.")
        livehub.note(lab_of(board), f"placement loop STOPPED: {MAX_ITER} iterations used; "
                     f"the board is the user's now", stage="placeloop", refresh=False)
        return 3
    if not st["started"]:
        st["started"] = now

    bd = kicadlib.board_dir(board)
    fp = bd / "floorplan.json"
    if not fp.exists():
        print(f"no {fp}: write the floorplan first (blocks -> anchor at/rot)")
        return 2
    lab = lab_of(board)
    labd = ROOT / "boards" / lab
    if labd.exists():
        shutil.rmtree(labd)
    try:
        fpj = json.loads(fp.read_text(encoding="utf-8"))
        fp_desc = f"floorplan #{fpj.get('_iteration', '?')}, {len(fpj.get('blocks') or {})} block(s) pinned"
    except Exception:
        fp_desc = "floorplan.json"
    livehub.note(lab, f"iteration {n}/{MAX_ITER}: composing the placement from {fp_desc} "
                 f"(lanes, banks, packer) on the lab copy", stage="placeloop", iter=n,
                 max_iter=MAX_ITER, refresh=False)
    t0 = time.time()
    # block-templates.json (the human's measured slots) is NOT passed: applying it puts the
    # attached 3V3 bank in two blocks and the composer refuses (2026-09-15); the rule solver's
    # ring is ~1 mm looser than the human's and that is the price for now.
    rc, out = sh([str(HERE / "autolayout_k.py"), "--board", board, "--place-only", "--no-fit-outline"])
    placed_ok = rc == 0
    livehub.note(lab, (f"iteration {n}: placed in {round(time.time() - t0)} s; scoring "
                       f"(placescore, placereview, overlaps by block)") if placed_ok else
                 f"iteration {n}: the engine could NOT place the board (see the scorecard)",
                 stage="placeloop", iter=n, max_iter=MAX_ITER)
    fit_line = next((l.strip() for l in out.splitlines() if "fits the envelope" in l or "DOES NOT FIT" in l), "")
    pinned = next((l.strip() for l in out.splitlines() if "floorplan:" in l), "")

    card = {"iter": n, "board": board, "placed": placed_ok, "fit": fit_line, "floorplan": pinned,
            "seconds": round(time.time() - t0, 1), "hard": None, "hard_detail": [],
            "review": None, "review_score": None, "hpwl": None, "png": None}
    outd = ROOT / ".tmp" / "placeloop" / board
    if placed_ok:
        rc2, ps = sh([str(HERE / "kicadrun.py"), "--board", lab, "placescore.py", "--from", "@snap", "--json"])
        try:
            j = json.loads(ps[ps.index("{"):ps.rindex("}") + 1])
            hard = j.get("hard", {})
            cnt = 0
            det = []
            for k, v in hard.items():
                if isinstance(v, dict) and v.get("count"):
                    cnt += v["count"]; det.append(f"{k} {v['count']}")
                elif isinstance(v, list) and v:
                    cnt += len(v); det.append(f"{k} {len(v)}")
            card["hard"], card["hard_detail"] = cnt, det
            card["hpwl"] = (j.get("cost") or {}).get("hpwl_mm")
        except Exception:
            card["hard_detail"] = ["placescore gave no JSON"]
        rc3, rv = sh([str(HERE / "placereview.py"), "--board", lab, "--json", str(outd / f"iter-{n}-review.json")])
        rp = outd / f"iter-{n}-review.json"
        if rp.exists():
            rev = json.loads(rp.read_text(encoding="utf-8"))
            card["review_score"] = review_score(rev)
            card["review"] = {
                "satellites_far": sum(1 for s_ in rev["satellites"] if s_["far"]),
                "satellites": len(rev["satellites"]),
                "blocks_strayed": [(b["block"], len(b["strays"]), b["worst_mm"]) for b in rev["blocks"] if b["strays"]],
                "edges_unmet": [(e["block"], e["wants"], e["gap_mm"]) for e in rev["edges"] if not e["ok"]],
                "far_apart": [(p["a"], p["b"], p["shared"], p["mm"]) for p in rev["adjacency"][:5]],
            }
        try:
            card["by_block"] = overlaps_by_block(bd, lab)
        except Exception as ex:   # the scorecard must never fail the iteration
            card["by_block"] = {"error": str(ex)}
        png = outd / f"iter-{n}.png"
        sh([str(HERE / "boardview_k.py"), "--board", lab, "--ratsnest", "--size", "1400", "-o", str(png)])
        card["png"] = str(png) if png.exists() else None
    else:
        card["hard_detail"] = [l.strip() for l in out.splitlines() if "cannot fit" in l or "Error" in l][-2:]

    st["iters"].append(card)
    save_state(board, st)
    (outd / f"iter-{n}.json").write_text(json.dumps(card, indent=1), encoding="utf-8")
    if placed_ok:
        bb = card.get("by_block") or {}
        worst = [f"{k[0]}x{k[1]} ({len(v)})" if isinstance(k, tuple) else f"{k} ({len(v)})"
                 for k, v in sorted((bb.get("pairs") or {}).items(), key=lambda kv: -len(kv[1]))[:4]]
        r = card.get("review") or {}
        livehub.note(lab, f"iteration {n} scored -- satellites far {r.get('satellites_far')}/{r.get('satellites')}"
                     + (f"; overlapping blocks: {', '.join(worst)}" if worst else "; no block overlaps")
                     + (f"; outside outline: {len(bb.get('outside') or [])}" if bb.get("outside") else ""),
                     stage="placeloop", iter=n, max_iter=MAX_ITER, hard=card["hard"],
                     review=card["review_score"], hpwl=card["hpwl"], png=card["png"], refresh=False)

    # ---- the one-screen summary -------------------------------------------------------------
    print(f"PLACELOOP {board}  iteration {n}/{MAX_ITER}  ({card['seconds']} s)")
    if pinned:
        print(f"  {pinned}")
    print(f"  placed: {'yes' if placed_ok else 'NO'}   {fit_line}")
    if placed_ok:
        print(f"  hard violations: {card['hard']}   {', '.join(card['hard_detail'])}")
        print(f"  HPWL {card['hpwl']} mm   review score {card['review_score']} (lower is better)")
        r = card["review"] or {}
        print(f"  satellites far: {r.get('satellites_far')}/{r.get('satellites')}")
        for b, k, w in r.get("blocks_strayed", [])[:8]:
            print(f"    strayed  {b:<20} {k} member(s), worst {w} mm")
        for b, e, g in r.get("edges_unmet", []):
            print(f"    edge     {b:<20} wants {e}, {g} mm from it")
        for x, y, k, mm in r.get("far_apart", [])[:4]:
            print(f"    apart    {x} <-> {y}: {k} net(s), {mm} mm")
        bb = card.get("by_block") or {}
        if bb.get("pairs"):
            print("  overlapping BLOCKS (fix the floorplan here):")
            for k, v in list(bb["pairs"].items())[:10]:
                print(f"    {k:<36} {len(v)} pair(s): " + ", ".join(f"{a}/{b}" for a, b in v[:3]))
        if bb.get("outside"):
            print("  outside the outline: " + ", ".join(f"{m}({b})" for m, b in bb["outside"][:10]))
        if bb.get("holes"):
            print("  on a mounting hole:  " + ", ".join(f"{m}({b})" for m, b, _h in bb["holes"][:10]))
        print(f"  render: {card['png']}")
    else:
        for l in card["hard_detail"]:
            print(f"  {l}")
    # ---- stall detection ----------------------------------------------------------------------
    hist = [(c.get("hard"), c.get("review_score")) for c in st["iters"] if c.get("placed")]
    if len(hist) >= STALL_ITERS + 1:
        best_before = min((h for h in hist[:-STALL_ITERS]), key=lambda h: (h[0] if h[0] is not None else 1e9, h[1] or 1e9))
        recent = hist[-STALL_ITERS:]
        if all((h[0] if h[0] is not None else 1e9, h[1] or 1e9) >= (best_before[0] if best_before[0] is not None else 1e9, best_before[1] or 1e9) for h in recent):
            print(f"  STALL: {STALL_ITERS} iterations without improvement on hard violations or review score. "
                  f"Stop changing the floorplan and hand the board to the user.")
            livehub.note(lab, f"STALL: {STALL_ITERS} iterations without improvement -- handing the board "
                         f"to the user", stage="placeloop", iter=n, max_iter=MAX_ITER, refresh=False)
    left = MAX_ITER - n
    mins = int((time.time() - st["started"]) / 60)
    print(f"  budget: {left} iteration(s), {MAX_MINUTES - mins} min left")
    return 0


def apply(board: str) -> int:
    st = load_state(board)
    if not st["iters"]:
        print("nothing to apply: no iteration has run"); return 2
    last = st["iters"][-1]
    if not last.get("placed") or (last.get("hard") or 0) != 0:
        print(f"REFUSED: last iteration has {last.get('hard')} hard violation(s) / placed={last.get('placed')}. "
              f"The board is written only from a clean scorecard, the same rule as the rest of the pipeline.")
        return 1
    lab = ROOT / "boards" / lab_of(board)
    src = lab / f"{lab_of(board)}.kicad_pcb"
    dst = kicadlib.board_dir(board) / f"{board}.kicad_pcb"
    if not src.exists():
        print(f"lab board missing: {src}"); return 2
    shutil.copyfile(src, dst)
    print(f"applied iteration {last['iter']} to {dst}")
    livehub.note(board, f"iteration {last['iter']} APPLIED to the board (0 hard violations)",
                 stage="placeloop", hard=0, review=last.get("review_score"), hpwl=last.get("hpwl"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--reset", action="store_true", help="start a new loop (new iteration and time budget)")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true", help="copy the last CLEAN lab result onto the board")
    a = ap.parse_args()
    if a.reset:
        p = state_path(a.board)
        if p.exists():
            p.unlink()
        print("loop reset"); return 0
    if a.status:
        st = load_state(a.board)
        for c in st["iters"]:
            print(f"  iter {c['iter']}: placed={c['placed']} hard={c['hard']} review={c['review_score']} hpwl={c['hpwl']}")
        if not st["iters"]:
            print("  no iterations yet")
        return 0
    if a.apply:
        return apply(a.board)
    return iterate(a.board)


if __name__ == "__main__":
    sys.exit(main())
